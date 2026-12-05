# Proposal: Scheduled TTS Voice Broadcast Alarm (`baoserver_alarm-tts-reminder`)

## Why

1. **Scheduled Text Broadcast Gap**: Users can trigger immediate **「文字廣播」** (`tts_broadcast` via `/api/portal/devices/{devid}/mqtt/speak`) and can set **「本機鬧鐘」** (`box_alarms`) with either `"default"` or `"youtube"` ringtones, but cannot schedule spoken reminders (e.g., medication, school pickup, meeting alerts) directly on a recurring or one-shot alarm.
2. **Reliable Speaker Execution**: `box_alarms` already uses `BizSchedule/setBigMaster` (`baoserver/edge/mqtt_push.py`) so the XiaoBao speaker triggers at exact alarm time and pulls `GET /ainirobot/alarm/{alarm_id}.m4a` (`baoserver/main.py`) locally without depending on a live MQTT push at the exact wake-up second.

## What Changes

1. **Third Ringtone Type `"tts"` (`box_controls.py`, `mqtt_push.py`)**:
   - Extend `VALID_RINGTONE_TYPES` from `{"default", "youtube"}` to `{"default", "youtube", "tts"}`.
   - When `ringtone_type == "tts"`, `ringtone_source` stores the broadcast text (`1..200` chars, control-char scrubbed), `ringtone_title` stores a concise display summary (`<= 120` chars), and `build_alarm_push_sequence()` treats `"tts"` identically to `"youtube"` as a `BigMaster` alarm (`soundUrl: .../ainirobot/alarm/{alarm_id}.m4a`).
2. **Pre-Rendered Faststart M4A TTS Cache (`baoserver/portal/alarm_tts_cache.py` <= 220 LOC)**:
   - Synthesize spoken audio using the device's effective TTS provider/voice/speed (`runtime_tts.synthesize_tts_preview` / `PortalRuntime`), encode to `audio/mp4` (`-movflags +faststart`) via `ffmpeg`, and cache under `<state_dir>/alarm_tts/<alarm_id>_<sha256>.m4a` on alarm create/update (and on demand if missing).
   - `GET /ainirobot/alarm/{alarm_id}.m4a` serves the cached M4A via `file_range.serve_file_range()` (`200`/`206`/`416`), with graceful fallback to on-demand synthesis or `serve_fallback_alarm_chime_wav()` if synthesis fails.
3. **Inline Alarm Preview & Mobile-Compact UI (`box_alarms.js` <= 495 LOC, `mqtt_routes.py` <= 400 LOC)**:
   - Extend `POST /api/portal/devices/{devid}/alarms/preview-ringtone` to accept `ringtone_type: "tts"` and `ringtone_source: <text>`, pushing the synthesized/cached preview URL to the speaker via `push_audio_to_speaker()`.
   - Add `<option value="tts">合成語音提醒</option>` to `box_alarms.js` reusing the existing `alarm-yt-cell-wrap` slot (`0px` layout shift, zero `innerHTML`, zero inline `style=`) with a single stateful `預聽` / `停止` toggle button.

## Capabilities

- Scheduled one-shot or recurring (`daily`, `weekdays`, `weekends`, custom `1..7`) synthesized voice broadcasts via native speaker `setBigMaster` alarms.
- Pre-rendered faststart M4A cache for `< 5ms` wake-up delivery and resilience against transient TTS/cloud outages at alarm time.
- One-click inline speaker `預聽` / `停止` toggle directly inside the `/portal/settings` alarm row and add-row, mobile-safe at `390x844`.

## Impact

- **Zero DB schema breaking migration required**: Existing `box_alarms` v9 columns (`ringtone_type`, `ringtone_source`, `ringtone_title`) already store arbitrary `TEXT` strings cleanly; `alarm_sync` on MQTT reconnect automatically re-pushes `"tts"` `BigMaster` alarms.
- **Multi-tenant isolated**: `alarm_tts` cache keys include `alarm_id` + content/voice/speed hash, and all alarm CRUD/preview routes enforce `assert_device_owner(devid, user_id)`.
