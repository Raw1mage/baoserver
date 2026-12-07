# Errors: SSOT Playback State Machine

## Error Catalogue

| Code | HTTP / Channel | Trigger | Recovery / Behavior |
|---|---|---|---|
| `PLAYBACK_DEADLINE_ABORTED` | Voice / Actor Gate | `cancel_ev` set or 4.5s deadline expired inside `DevicePlaybackActor` commit gate | Abort queue/DB mutation; return deadline filler text so speaker & SSOT stay aligned. |
| `PLAYBACK_EPOCH_STALE` | Internal Side-Effect / Proxy | Side-effect, `_PENDING_YT_PREVIEWS`, or `RangeAudioProxy` callback carries `epoch_id != current.epoch_id` | Discard stale callback/preview; log `playback.epoch_stale` without mutating state. |
| `PLAYBACK_UPSTREAM_502` | `RangeAudioProxy` | Upstream ytlite/audio fetch returns 502/504 or `YtliteError` for bound `(devid, epoch_id)` | Actor transitions `media_channel` -> `error` (`error_code="PLAYBACK_UPSTREAM_502"`), bumps `state_seq`, publishes SSE. |
| `PLAYBACK_QUEUE_EMPTY` | Portal REST / Actor | `resume`, `next`, `prev`, or `jump` requested when queue is empty | Return `400 PORTAL_INVALID_INPUT` without mutating `state_seq`. |
| `PLAYBACK_SSE_BACKPRESSURE` | SSE `EventBus` | Slow SSE client exceeds per-subscriber buffer (`maxsize=32`) | Coalesce/keep latest snapshot so client never receives torn or stale intermediate state. |
| `PLAYBACK_STALE_SEQ_IGNORED` | Frontend Reducer | Client receives REST/SSE payload with `state_seq <= lastAppliedSeq` | Drop stale payload silently on UI; preserve higher-seq state. |
| `NAG_LISTEN_WINDOW_ACTIVE` | `AlarmNagScheduler` | `tick()` evaluates a nagging alarm during `nag_playing` or `nag_listening` (12s VAD window) | Defer `next_nag_at` until listen window completes so `action=13` never triggers `force disableVad`. |
