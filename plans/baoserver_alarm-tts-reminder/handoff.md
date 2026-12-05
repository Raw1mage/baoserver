# Handoff: Scheduled TTS Voice Broadcast Alarm (`baoserver_alarm-tts-reminder`)

## Execution Contract
- Target lifecycle state: `planned` -> `implementing` -> `verified`.
- Scope: `baoserver/portal/{box_controls.py,box_controls_routes.py,mqtt_routes.py,alarm_tts_cache.py,runtime_tts.py}`, `baoserver/edge/mqtt_push.py`, `baoserver/main.py`, `baoserver/portal/static/box_alarms.js`, and `baoserver/tests/test_alarm_ringtone_and_silent_yt.py`.

## Required Reads
- `plans/baoserver_alarm-tts-reminder/design.md` (`DD-1`..`DD-3`)
- `plans/baoserver_alarm-tts-reminder/data-schema.json`
- `baoserver/edge/mqtt_push.py` (lines 106-193)
- `baoserver/portal/box_controls.py` & `baoserver/portal/static/box_alarms.js`

## Stop Gates In Force
1. **Zero `setBigMaster` Regression**: `"youtube"` and `"default"` alarm flows MUST remain 100% unchanged; `"tts"` MUST share the `cancelBigMaster -> delete_alarm -> setBigMaster` safety sequence.
2. **Wake-Up Resilience**: `/ainirobot/alarm/{alarm_id}.m4a` MUST serve cached faststart M4A when available and fall back to `serve_fallback_alarm_chime_wav()` if TTS fails.
3. **Frontend Runbook & Security**: `0` `innerHTML`, `0` inline `style=`, `0px` layout shift when switching ringtone type, stateful `預聽`/`停止` toggle, `390x844` mobile parity.
4. **LOC Ceilings**: `box_controls.py <= 500`, `alarm_tts_cache.py <= 220`, `box_alarms.js <= 495`, `mqtt_routes.py <= 400`.

## Execution-Ready Checklist
- [x] IDEF0 (`idef0.A0.svg`, `idef0.A2.svg`, `idef0.A3.svg`) & GRAFCET (`grafcet.svg`) validated and rendered
- [x] `proposal.md`, `design.md`, `spec.md`, `data-schema.json`, `errors.md`, `observability.md`, `sequence.json`, `test-vectors.json`, `tasks.md` authored
- [ ] `pkcs12` / `★main` sign-off on open design choices in `design.md` before `implementing` dispatch
