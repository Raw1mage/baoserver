# Handoff: baoserver_playback-studio

## Execution Contract

- Plan package is in draft/planned review state for `pkcs12` & `★main` approval. **Zero product code edits** may begin until Wave 1 is explicitly dispatched.
- Implementing workers must execute Wave-by-Wave (`W1 -> W2 -> W3 -> W4`), keeping every `.py` and `.js` file `< 900` LOC, zero `innerHTML`/XSS sinks, and ticking `tasks.md` via `producer.ts spec_tick_task`.

## Required Reads

- `plans/baoserver_playback-studio/idef0.json`
- `plans/baoserver_playback-studio/grafcet.json`
- `plans/baoserver_playback-studio/design.md`
- `plans/baoserver_playback-studio/data-schema.json`
- `plans/baoserver_playback-studio/test-vectors.json`
- `plans/baoserver_standalone-media/design.md`

## Stop Gates In Force

- **User/Duty Officer Approval Gate**: Do not start Wave 1 implementation until `pkcs12` approves `plans/baoserver_playback-studio/`.
- **Flat 1-Level IA Gate**: Playback Studio views and per-box remote playback controls MUST plug into a 1-level flat Portal Navigation / Tree (zero 2nd/3rd-level nested tab bars, zero duplicate controls).
- **Module Size & CSP Gate**: Reject any PR/commit that pushes `media_prefs.js`, `box_controls.js`, or any new file `>= 900` LOC or introduces `innerHTML`.

## Execution-Ready Checklist

- [x] IDEF0 (`A0` -> `A1..A5`) and GRAFCET (`G0` + `G5`) validated and rendered to SVGs.
- [x] SQLite `v10` schema, 5-pillar architecture, and Wave 1..4 modular tasks authored without scaffold markers.
- [ ] `pkcs12` reviews and approves `plans/baoserver_playback-studio/` for Wave 1 dispatch.
