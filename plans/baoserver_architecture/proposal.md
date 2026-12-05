# Proposal: baoserver_architecture

## Why

- `baoserver/` has grown organically across multiple feature waves (`plans/baoserver`, `baoserver_web-portal`, `baoserver_ytlite-control`, `baoserver_standalone-media`, `baoserver_multi-tenant-layering`, `baoserver_playback-studio`) into **94 production files (36,972 LOC)** without a single system-wide IDEF0 code map (`module_contract`).
- Ground-truth brownfield metrics (`work/baoserver/brownfield-inventory.md`, git `2c8fca47`) show:
  - **11 files > 800 LOC** (including `agent/cmsai_hook.py` at **1,313 LOC** exceeding the `1,000` LOC hard ceiling).
  - **2 import cycles (`SCC > 1`)**: `baoserver.portal.db <-> baoserver.portal.migrations` and `baoserver.portal.http_server <-> baoserver.portal.web_app`.
  - **17 cross-layer upward imports** (`core -> providers`, `agent -> edge/portal`, `edge -> agent/portal`).
  - **SSR/REST conflation** in `web_app.py`, `media_prefs_routes.py`, `ytlite_routes.py`, `users_routes.py` and **2-level nested Portal tabs + duplicate controls** (`首頁` vs Brand Logo, Owner Invites on Dashboard & `/portal/users`, `.js-open-vault` jumps, legacy `#llm_provider`).
  - **Test timing race** in `test_v7_mqtt_broker.py:326` (`193/194` pass in full suite, `3/3` standalone).

## Original Requirement Wording (Baseline)

- 「要更新plan，好好設計，用idef0 modulization整理已經寫好的碼」
- "Design and validate a System-Wide `baoserver` IDEF0 Hierarchical Modularization Plan at `plans/baoserver_architecture/` (promoted to `planned` for `pkcs12` review), covering all existing 94 production files (36,972 LOC) plus all approved target capabilities (1-Level Flat Tree Portal IA, Pro Playback Studio, Hardware/MQTT Prev-Next fix, and decomposing all 11 monoliths >800 LOC, 2 import cycles, and 17 upward cross-layer imports)."

## Requirement Revision History

- 2026-12-05: Initial system-wide `baoserver_architecture` package created via `plan-init.ts`, 2-level IDEF0 (`A0` -> `A1..A6` -> `A11..A63`, 135 mapped module paths covering 94/94 brownfield files + 41 new split/studio modules) and GRAFCET (`G0` + `G6`) validated and rendered before prose.

## Effective Requirement Description

1. **System-Wide IDEF0 Code Map (`idef0.json` + `module_contract`)**: Map 100% of `baoserver/` production modules across 6 strict dependency layers (`A1` Core -> `A2` Edge -> `A3` Providers -> `A4` Agent -> `A5` Portal Store/Runtime -> `A6` Portal Views/Routes/Static), with facades `<= 500` LOC (target `300`) and leaves `<= 800` LOC (hard ceiling `< 1,000`).
2. **Eliminate Monoliths, Cycles & Upward Imports**: Split all 11 files `> 800` LOC (`cmsai_hook.py` 1,313, `llm_direct.py` 890, `box_controls.js` 881, `config.py` 876, `runtime.py` 865, `style.css` 859, `media_prefs.js` 858, `mqtt_broker.py` 857, `weather.py` 854, `web_app.py` 846, `app.js` 827) plus key 501–800 LOC files; break both `SCC > 1` cycles; invert all 17 upward imports via `core/media_models.py` and `edge/ports.py` Protocol injection.
3. **Flatten Portal IA & Integrate Playback Studio**: Remove redundant `首頁` tab (fold into Brand Logo `<a class="brand" href="/portal/">`), flatten `#portal-main-views` + `#portal-settings-tabs` into a **1-Level Flat Sidebar Tree**, remove `.js-open-vault` jumps and legacy `#llm_provider`, deduplicate Owner Invites (keep only in `/portal/users`), and integrate Playback Studio (`播放清單`, `探索與搜尋`, `播放紀錄`, `頻道與過濾`, `遠端遙控`, Sticky Mini-Player) + `v10` persistence + `/intent/invoke` Prev/Next fix.
4. **Phased Safe Migration (Waves 0–6)**: Preserve thin re-exports during each wave so all 194+ unit tests stay green at every step, concluding with facade instantiation smoke checks and publishing the measured before/after delta ledger to `gdrive:products/cmsai/metrics/`.

## Scope

### IN
- `plans/baoserver_architecture/` full `software`-profile specification package with `module_contract` enabled.
- 1:1 mapping of all 94 existing production files + 41 new modular/studio files in `idef0.json`.
- Brownfield-to-target refactor table, plan consolidation matrix, and Wave 0–6 migration roadmap.

### OUT
- Editing any `baoserver/` source or test files during this planning pass.
- Deleting or mutating verified/archived historical plans (`baoserver_ytlite-control`, `baoserver_standalone-media`, `baoserver_unified-membership`).

## Non-Goals

- Changing external wire protocols on Side A (`h2asr`, `h2tts`, `/intent/invoke`, `:1883` Aliyun MQTT) except fixing the missing `next_command`/`previous_command`/`key_next`/`key_previous` handlers and generalizing `action=13`.

## Constraints

- `plan-validate.ts --target-state planned --placeholders block` MUST pass with 0 module blockers (`split: <path>` waives existing monoliths in `tasks.md` at `planned` state).
- Every `.py` and `.js` leaf module target is `<= 800` LOC (hard `< 1,000`), every facade `<= 500` LOC, zero `innerHTML` in JS.

## What Changes

- Establishes `plans/baoserver_architecture/idef0.json` as the single source of truth code map for all of `baoserver/`.
- Consolidates remaining open implementation work from `baoserver_playback-studio` (`planned`), `baoserver_web-portal` (`implementing`), and `baoserver_multi-tenant-layering` (`implementing`, T10 cross-repo gate) into Waves 0–6.

## Capabilities

### New Capabilities
- `system-wide-idef0-codemap`: Full `module_contract` coverage across `A1..A6` with zero unmapped sources.
- `strict-layered-dependency-dag`: Zero import cycles (`SCC=1`) and zero upward cross-layer imports (`17 -> 0`).
- `flat-1-level-portal-ia`: Single-level flat sidebar tree with Brand Logo Home, unified AI/Box views, and Playback Studio.

### Modified Capabilities
- `baoserver-core-edge-providers-agent-portal`: Modular decomposition of all 11 `> 800` LOC monoliths and SSR/REST route separation.

## Impact

- Affected codebase: All 94 production files in `baoserver/` (decomposed into ~135 clean modules across Waves 0–6) + `baoserver/tests/test_v7_mqtt_broker.py` timing stabilization.
