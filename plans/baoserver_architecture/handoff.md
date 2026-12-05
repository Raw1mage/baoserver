# Handoff: baoserver_architecture

## Execution Contract

- This plan (`plans/baoserver_architecture/`) is in `planned` state for `pkcs12` review. **Zero edits to `baoserver/`** are permitted until Wave 0 is dispatched.
- Execution follows `plan-builder` §12.4 Mode B (`idef0-hierarchical-modularization`): Wave 0 -> Wave 6, preserving thin re-exports during transitions and running `unittest` + facade smoke checks after every wave.
- Upon Wave 6 completion, publish the measured before/after delta ledger to `gdrive:products/cmsai/metrics/`.

## Required Reads

- `plans/baoserver_architecture/idef0.json`
- `plans/baoserver_architecture/grafcet.json`
- `plans/baoserver_architecture/design.md`
- `plans/baoserver_architecture/tasks.md`
- `work/baoserver/brownfield-inventory.md`
- `plans/baoserver_playback-studio/design.md`

## Stop Gates In Force

- **Plan Approval Gate**: Wait for `pkcs12` approval before starting Wave 0.
- **Ceiling & Cycle Gate**: Every wave must leave `194+` tests green; Wave 6 must achieve `0` files `> 800` LOC, `0` `SCC > 1` cycles, `0` upward cross-layer imports, and `0` `module_contract` blockers.

## Execution-Ready Checklist

- [x] Hierarchical IDEF0 (`A0` -> `A1..A6` -> `A11..A63`, 135 module paths covering 94/94 brownfield files) validated and rendered (`idef0.A0.svg`..`idef0.A6.svg`).
- [x] GRAFCET (`G0` + `G6`) validated and rendered (`grafcet.svg`, `grafcet.S6.svg`).
- [x] Old -> New refactor mapping table (`design.md`), Plan Consolidation Matrix, and Wave 0–6 tasks authored.
- [ ] `pkcs12` approves `plans/baoserver_architecture/` for Wave 0 dispatch.
