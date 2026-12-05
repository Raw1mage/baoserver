# Tasks: Scheduled TTS Voice Broadcast Alarm (`baoserver_alarm-tts-reminder`)

- [ ] **T1: `box_controls.py` & `mqtt_push.py` `"tts"` Ringtone Support**
  - Extend `VALID_RINGTONE_TYPES` in `baoserver/portal/box_controls.py` (`<= 500` LOC) with `"tts"`, validate `1..200` char `ringtone_source` text (scrubbing control chars), and set `ringtone_title` summary (`<= 120` chars).
  - Update `involves_bigmaster` in `baoserver/edge/mqtt_push.py` (`<= 220` LOC) to treat `"tts"` identically to `"youtube"` (`setBigMaster` + `cancelBigMaster`).

- [ ] **T2: Pre-Rendered Faststart M4A Cache (`alarm_tts_cache.py` <= 220 LOC)**
  - Implement `baoserver/portal/alarm_tts_cache.py` reusing `runtime_tts.py` device effective TTS provider/voice/speed and `ffmpeg -movflags +faststart`, writing atomically under `<state_dir>/alarm_tts/`.
  - Wire `GET /ainirobot/alarm/{alarm_id}.m4a` in `baoserver/main.py` (`<= 360` LOC) for `ringtone_type == "tts"` via `file_range.serve_file_range()` with on-demand synthesis and `serve_fallback_alarm_chime_wav()` fallback.
  - Trigger background pre-render on `create_alarm`/`update_alarm` and clean up stale files on delete/switch to `"default"`.

- [ ] **T3: Inline TTS Preview & Compact `box_alarms.js` UI (`<= 495` LOC)**
  - Extend `POST /api/portal/devices/{devid}/alarms/preview-ringtone` (`box_controls_routes.py` + `mqtt_routes.py` `<= 400` LOC) to support `ringtone_type="tts"`.
  - Add `<option value="tts">合成語音提醒</option>` in `baoserver/portal/static/box_alarms.js` reusing `alarm-yt-cell-wrap` (`0px` layout shift, `1..200` char input, stateful `預聽`/`停止` toggle, `0` `innerHTML`, `0` inline `style=`).

- [ ] **T4: Verification & Gates**
  - Extend `baoserver/tests/test_alarm_ringtone_and_silent_yt.py` with `"tts"` CRUD, `setBigMaster`, M4A cache/fallback, and preview tests.
  - Verify `0` `innerHTML`, `0` upward imports, `0` SCC cycles, LOC ceilings, and mobile `390x844` layout parity.
