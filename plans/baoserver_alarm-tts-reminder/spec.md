# Specification: Scheduled TTS Voice Broadcast Alarm (`baoserver_alarm-tts-reminder`)

## Purpose

Extend `box_alarms` with a third ringtone type `"tts"` (`合成語音提醒`) so users can schedule recurring or one-shot synthesized voice broadcasts via native `BizSchedule/setBigMaster` alarms, backed by pre-rendered faststart M4A caching and inline speaker preview.

## Requirements

### Requirement: TTS Alarm Persistence & BigMaster Push
`box_controls.py` MUST accept `ringtone_type == "tts"` with `1..200` character `ringtone_source` text, and `mqtt_push.build_alarm_push_sequence()` MUST emit `BizSchedule/setBigMaster` (`soundUrl: .../ainirobot/alarm/{alarm_id}.m4a`) for `"tts"` alarms.

#### Scenario: Creating a daily TTS reminder alarm
- GIVEN an authenticated owner creates an alarm for `07:30` `daily` with `ringtone_type="tts"` and `ringtone_source="記得吃維他命"`
- WHEN `create_alarm()` persists to `box_alarms` and `try_push_alarm()` executes
- THEN `build_alarm_push_sequence()` emits `cancelBigMaster`, `delete_alarm`, and `setBigMaster` pointing to `/ainirobot/alarm/{alarm_id}.m4a`.

### Requirement: Pre-Rendered Faststart M4A Cache & Chime Fallback
`alarm_tts_cache.py` MUST synthesize speech using the device's effective TTS provider/voice/speed, encode to `audio/mp4` (`-movflags +faststart`), cache atomically under `<state_dir>/alarm_tts/`, and fall back cleanly to on-demand synthesis or WAV chime on error.

#### Scenario: Speaker pulls alarm audio at scheduled time
- GIVEN a pre-rendered `.m4a` exists for `alarm_id` and current `(text, voice, speed)` hash
- WHEN the speaker requests `GET /ainirobot/alarm/{alarm_id}.m4a`
- THEN `baoserver` serves the cached `audio/mp4` via chunked byte-range response (`200`/`206`).

### Requirement: Inline Speaker Preview & Mobile-Compact Zero-innerHTML UI
`POST /api/portal/devices/{devid}/alarms/preview-ringtone` MUST support `ringtone_type="tts"`, and `box_alarms.js` MUST provide `<option value="tts">合成語音提醒</option>` reusing `alarm-yt-cell-wrap` with stateful `預聽`/`停止` toggle and zero `innerHTML`.

#### Scenario: User previews TTS alarm text on speaker
- GIVEN the user selects `合成語音提醒`, enters `"出門記得帶鑰匙"`, and clicks `預聽`
- WHEN `POST /api/portal/devices/{devid}/alarms/preview-ringtone` succeeds
- THEN the speaker plays the synthesized voice and the button toggles to `停止` with `0` `innerHTML`.

## Acceptance Checks

1. `rg -n "innerHTML" baoserver/portal/static/box_alarms.js` returns 0 matches.
2. `box_controls.py <= 500` LOC, `alarm_tts_cache.py <= 220` LOC, `box_alarms.js <= 495` LOC.
3. `test_alarm_ringtone_and_silent_yt.py` passes all existing tests plus new `"tts"` CRUD, `setBigMaster`, M4A cache/fallback, and preview tests.
