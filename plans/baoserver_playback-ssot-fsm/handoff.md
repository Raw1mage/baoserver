# Handoff: baoserver_playback-ssot-fsm

## Execution Contract

- **Plan Package**: `plans/baoserver_playback-ssot-fsm/`
- **Target State**: `planned` (ready for implementation wave dispatch; do NOT modify `baoserver/` until an implementing work order is issued)
- **Milestones**: `M1` (Actor, `v13` SQLite, EventBus) -> `M2` (NLU Telemetry, Debounce, Proxy Error, MQTT Reset) -> `M3` (4.5s Deadline Gate, Interrupt Policy, LLM `media_control`) -> `M4` (Persistent `resp.stream` SSE & Frontend Monotonic Reducer)

## Required Reads

- `plans/baoserver_playback-ssot-fsm/idef0.json` & `grafcet.json`
- `plans/baoserver_playback-ssot-fsm/design.md`
- `plans/baoserver_playback-ssot-fsm/data-schema.json`
- `plans/baoserver_playback-ssot-fsm/tasks.md`

## Stop Gates In Force

- Zero real speaker audio triggers or live CT 510 mutations during unit/integration testing.
- Every `baoserver/` Python/JS module must remain `<= 800` LOC with zero circular imports and zero `innerHTML` XSS sinks.
- `device_playback_state` `v13` migration must remain idempotent and backward-compatible with `play_state` CHECK constraints.

## Execution-Ready Checklist

- [x] IDEF0 (`idef0.json` + `idef0.A0.svg`) validated & generated
- [x] GRAFCET (`grafcet.json` + `grafcet.svg`, `grafcet.S2.svg`) validated & generated
- [x] `proposal.md`, `spec.md`, `design.md`, `tasks.md`, `data-schema.json`, `sequence.json`, `errors.md`, `observability.md`, `test-vectors.json` authored
- [ ] `specbase_plan_check` / `plan-validate.ts --target-state planned --placeholders block` passes with 0 blockers
