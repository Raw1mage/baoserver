# Design: Scheduled TTS Voice Broadcast Alarm (`baoserver_alarm-tts-reminder`)

## Context

`baoserver` currently supports:
1. Immediate **「文字廣播」** (`tts_broadcast` in `baoserver/edge/mqtt_push.py`, `1..200` chars) via `POST /api/portal/devices/{devid}/mqtt/speak`.
2. **「本機鬧鐘」** (`box_alarms` in `baoserver/portal/box_controls.py`, `baoserver/portal/static/box_alarms.js`) supporting `"default"` and `"youtube"` ringtone types, where `"youtube"` alarms push `BizSchedule/setBigMaster` (`soundUrl: .../ainirobot/alarm/{alarm_id}.m4a`) so the XiaoBao speaker fires at the exact scheduled minute and pulls the audio stream over LAN HTTP (`GET /ainirobot/alarm/{alarm_id}.m4a` in `baoserver/main.py`).

To turn **「文字廣播」** into reliable scheduled/timed voice broadcasts (`定時可播放`), extending `box_alarms` with a third ringtone type **`"tts"`** (`合成語音提醒`) leverages the speaker's native `setBigMaster` alarm scheduler while pre-rendering and caching faststart `audio/mp4` on CT 510.

## Goals / Non-Goals

### Goals
- **IDEF0 `A1` (Validate & Persist TTS Alarm + `setBigMaster`)**: Extend `VALID_RINGTONE_TYPES` in `box_controls.py` (`<= 500` LOC) to `{"default", "youtube", "tts"}`, validate `1..200` char broadcast text, and update `build_alarm_push_sequence()` in `mqtt_push.py` (`<= 220` LOC) so `"tts"` emits `setBigMaster` (`soundUrl: .../ainirobot/alarm/{alarm_id}.m4a`) just like `"youtube"`.
- **IDEF0 `A2` (`A21`/`A22` — Pre-Render & Cache Faststart M4A)**: Synthesize speech using the device's effective TTS provider, voice, and speed (`runtime_tts.py`), transcode to `audio/mp4` (`-movflags +faststart`) via `ffmpeg`, and cache atomically in `baoserver/portal/alarm_tts_cache.py` (`<= 220` LOC) under `<state_dir>/alarm_tts/`.
- **IDEF0 `A3` (`A31`/`A32` — Serve Alarm Pull, Inline Preview & Compact UI)**:
  - Serve cached M4A on `GET /ainirobot/alarm/{alarm_id}.m4a` (`main.py`) via `file_range.serve_file_range()` (`200`/`206`/`416`), with on-demand synthesis and WAV chime fallback.
  - Extend `POST /api/portal/devices/{devid}/alarms/preview-ringtone` (`mqtt_routes.py`) to support `ringtone_type: "tts"`.
  - Add `<option value="tts">合成語音提醒</option>` in `box_alarms.js` (`<= 495` LOC) reusing `alarm-yt-cell-wrap` (`0px` layout shift, stateful `預聽`/`停止` toggle, `0` `innerHTML`, `0` inline `style=`).
- **IDEF0 `A4` (Verification)**: Unit/integration tests in `baoserver/tests/test_alarm_ringtone_and_silent_yt.py` and mobile `390x844` layout verification.

### Non-Goals
- Adding a separate server-side cron scheduler that depends on persistent live MQTT connections at wake-up time (using speaker-local `setBigMaster` is more reliable).
- Adding per-alarm voice/speed dropdown columns to the Excel alarm table (inherits device's configured TTS voice & speed by default to preserve `390x844` mobile density).

## Decisions

### DD-1: `setBigMaster` + Pre-Rendered M4A Cache vs Server-Push Cron
- **Choice**: Use `BizSchedule/setBigMaster` with `ringtone_type = "tts"` and `soundUrl = {pub}/ainirobot/alarm/{alarm_id}.m4a`, backed by pre-rendered faststart M4A files under `<state_dir>/alarm_tts/`.
- **Why**: XiaoBao speaker (`000000000000001`) already triggers `setBigMaster` alarms autonomously at the exact local minute and pulls `/ainirobot/alarm/{alarm_id}.m4a`. Pre-rendering on alarm create/update guarantees `< 5ms` response at alarm time and immunity to transient cloud TTS outages.
- **Fallback**: If cached M4A is missing when `/ainirobot/alarm/{alarm_id}.m4a` is requested, `alarm_tts_cache.py` synthesizes on demand; if synthesis also fails, `main.py` falls back to `serve_fallback_alarm_chime_wav(req)` so the alarm still rings.

### DD-2: `box_alarms` Field Mapping & Zero-Migration Reuse
- Reuse existing v9 `box_alarms` columns (`ringtone_type`, `ringtone_source`, `ringtone_title`):
  - `ringtone_type = "tts"`
  - `ringtone_source = <broadcast text>` (`1..200` chars, control chars stripped)
  - `ringtone_title = <first 36 chars summary>` (for display in compact badges/logs)
- On `box_controls.py` `create_alarm`/`update_alarm` with `ringtone_type == "tts"`, trigger non-blocking background pre-render via `alarm_tts_cache.prerender_async(...)` (deduplicated by `(alarm_id, content_hash)`). On alarm delete or switch back to `"default"`, clean up stale `.m4a` cache files for that `alarm_id`.

### DD-3: Inline Preview & Mobile-Compact `box_alarms.js` UI
- Extend `POST /api/portal/devices/{devid}/alarms/preview-ringtone` (`box_controls_routes.py` + `mqtt_routes.py`):
  - Accept `ringtone_type` (`"youtube"` default for backward compatibility, or `"tts"`).
  - For `"tts"`, synthesize/pre-render the text using the device's effective TTS provider/voice/speed, register a short-lived preview token/file, and push via `push_audio_to_speaker()`.
- In `box_alarms.js`:
  - `buildRingtoneSelect` includes `"default"` (`原廠鈴聲`), `"youtube"` (`自選 YouTube`), and `"tts"` (`合成語音提醒`).
  - Both `"youtube"` and `"tts"` share the exact same `alarm-yt-cell-wrap` container (`0px` height jump): switching to `"tts"` sets placeholder `"輸入定時廣播內容（1–200字）"`, `maxLength = 200`, and wires the single stateful `預聽` / `停止` toggle button to `{ ringtone_type: "tts", ringtone_source: text }`.

## Risks / Trade-offs

- **Voice/Speed Change After Alarm Save**: Cache key includes `sha256(text + provider + voice + speed)[:16]`, so if device TTS settings change later, the next `/ainirobot/alarm/{id}.m4a` pull detects hash mismatch and re-synthesizes cleanly.
- **LOC Ceilings**: Extracting `alarm_tts_cache.py` (`<= 220` LOC) keeps `box_controls.py <= 500` LOC and `main.py <= 360` LOC.

## Critical Files

- `baoserver/portal/box_controls.py` (`A1`, `<= 500` LOC)
- `baoserver/edge/mqtt_push.py` (`A1`, `<= 220` LOC)
- `baoserver/portal/alarm_tts_cache.py` (`A22`, `<= 220` LOC)
- `baoserver/portal/runtime_tts.py` (`A21`, `<= 220` LOC)
- `baoserver/main.py` (`A31`, `<= 360` LOC)
- `baoserver/portal/mqtt_routes.py` (`A31`, `<= 400` LOC)
- `baoserver/portal/static/box_alarms.js` (`A32`, `<= 495` LOC)
- `baoserver/tests/test_alarm_ringtone_and_silent_yt.py` (`A4`)

## Open Design Choices for `★main` / `pkcs12` Review
1. **Default Voice/Speed Inheritance**: Inherit device's configured `tts_voice` & `tts_speed` without adding extra table columns (keeps `390x844` Excel row compact); per-alarm voice override can be added later if requested.
2. **Text Length Cap**: `1..200` chars (matching `tts_broadcast` in `mqtt_push.py`).
