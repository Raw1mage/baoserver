# Specification: baoserver_architecture

## Purpose

Establish a strict, acyclic, 6-layer IDEF0 hierarchical module architecture (`A1..A6`) for the entire `baoserver/` codebase, eliminating all 11 monoliths (`> 800` LOC), 2 import cycles, and 17 upward cross-layer imports while delivering the 1-Level Flat Tree Portal IA and Pro Playback Studio (`v10`).

## Requirements

### Requirement: System-Wide IDEF0 Code Map & Size Ceilings
`plans/baoserver_architecture/idef0.json` SHALL map 100% of `baoserver/` production modules across `A1..A6` (`A11..A63`) under `.state.json.module_contract` (`leaf_target_lines: 800`, `source_roots: ["baoserver"]`). Every parent facade SHALL stay `<= 500` LOC (target `300`), and every leaf module SHALL stay `<= 800` LOC (hard ceiling `< 1,000`).

#### Scenario: Mode B brownfield extraction of all 11 monoliths
- **WHEN** Waves 1–5 complete
- **THEN** zero production files exceed `800` LOC (down from 11, including `cmsai_hook.py` reduced from `1,313` LOC to `<= 380` LOC facade + 3 leaf modules).

### Requirement: Acyclic Strict Layering (Zero Cycles, Zero Upward Imports)
Module dependencies SHALL flow strictly downward (`A6 -> A5 -> A4 -> A3 -> A2 -> A1`, with `main.py` as the sole composition root). Both `SCC > 1` cycles (`db <-> migrations`, `http_server <-> web_app`) and all 17 upward cross-layer imports SHALL be eliminated via `core/media_models.py`, `portal/db_schema.py`, and `edge/ports.py` Protocol injection.

#### Scenario: Static import graph check passes with zero violations
- **WHEN** the import graph analyzer runs after Wave 4
- **THEN** `SCC > 1` cycle count is `0` and upward cross-layer import count is `0`.

### Requirement: 1-Level Flat Tree Portal IA & Playback Studio Integration
The Web Portal (`A6`) SHALL replace the 2-tier nested tab maze (`#portal-main-views` -> `#portal-settings-tabs`) and redundant `首頁` nav tab with a **1-Level Flat Sidebar Tree** plus Brand Logo Home (`<a class="brand" href="/portal/">`). All `.js-open-vault` jumps, legacy `#llm_provider`, and duplicate Dashboard Owner Invites SHALL be removed, and Playback Studio (`播放清單`, `探索與搜尋`, `播放紀錄`, `頻道與過濾`, `遠端遙控`, Sticky Mini-Player) + SQLite `v10` + `/intent/invoke` Prev/Next fix SHALL be integrated cleanly with zero `innerHTML`.

#### Scenario: One-click peer navigation across all Portal views
- **WHEN** an authenticated user clicks any item in the 1-Level Flat Sidebar Tree
- **THEN** the target view renders in 1 click without secondary nested tab bars or cross-tab jumps.

### Requirement: Phased Backward-Compatible Waves & Delta Ledger
Execution SHALL proceed Wave-by-Wave (`Wave 0` -> `Wave 6`) preserving thin re-exports during transition, verifying facade instantiation smoke checks and all `194+` unit tests at every wave, and publishing the measured before/after delta ledger to `gdrive:products/cmsai/metrics/`.

#### Scenario: Wave 6 verification and metrics publication
- **WHEN** Wave 6 completes
- **THEN** `plan-validate.ts --placeholders block` passes with `0` module blockers, `194+` tests pass `100%`, and the before/after delta record is published to `gdrive:products/cmsai/metrics/`.

## Acceptance Checks

- `plan-validate.ts plans/baoserver_architecture --target-state planned --placeholders block` exits `0` with `0` module blockers.
- `specbase_diagram_validate` and `specbase_plan_check` pass cleanly.
- `git diff --name-only -- baoserver/` is empty during this planning pass.
