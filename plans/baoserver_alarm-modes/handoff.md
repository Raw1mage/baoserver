# Handoff: baoserver_alarm-modes

## Execution Contract
1. **Architecture & Boundaries**:
   - Follow `idef0.json` (`A1`–`A4`) and `design.md` (`DD-1`–`DD-5`).
   - Keep EVERY Python/JS file strictly `<= 800` LOC (`box_alarms.js <= 500`, `box_alarms_nag_ui.js <= 200`, `alarm_scheduler.py <= 350`).
   - Zero `innerHTML`, zero inline `style=`, zero upward imports (`core <- edge <- providers <- agent <- portal`).
   - Schema migration MUST be **`v12`** (`apply_v12_migration` in `baoserver/portal/migrations.py`), because `v11` already exists.
2. **Post-Deploy Live Check**:
   - After deploying to CT 510, run a 1-turn live test on speaker `000000000000001` to confirm `is_middle_result = 1` + `is_timeout = 1` opens the microphone automatically after a nag prompt.

## Required Reads
- `plans/baoserver_alarm-modes/design.md`
- `plans/baoserver_alarm-modes/data-schema.json`
- `plans/baoserver_alarm-modes/tasks.md`
- `baoserver/portal/migrations.py`
- `baoserver/portal/box_controls.py`
- `baoserver/edge/h2tts.py`
- `baoserver/edge/h2asr.py`
- `baoserver/edge/nlu_dispatch.py`

## Stop Gates In Force
- Stop immediately if any modified or new file exceeds `800` LOC (or `box_alarms.js > 500` LOC).
- Stop immediately if `nag` mode ever emits `BizSchedule/setBigMaster`.
- Stop immediately if any nag prompt text contains `"确认"`.

## Execution-Ready Checklist
- [x] IDEF0 & GRAFCET diagrams validated and rendered (`idef0.A0.svg`, `idef0.A2.svg`, `grafcet.svg`)
- [x] Schema `v12` verified against live `migrations.py` (`v11` already present)
- [x] Target file LOCs audited (`<= 537` LOC baseline across all targets)
- [x] Offline test vectors and post-deploy 1-turn live check specified
