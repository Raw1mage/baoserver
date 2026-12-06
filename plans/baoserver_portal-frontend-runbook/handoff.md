# Handoff: XiaoBao Portal Frontend Runbook Compliance (Phase 2)

## Execution Contract
- **Implementer**: `[Portal Engineer]`
- **Plan Package**: `plans/baoserver_portal-frontend-runbook/` (`state=planned`, base commit `597031c`)
- Execute Milestones 1 -> 2 -> 3 sequentially, keeping `#global-playback-dock` directly under `.portal-topbar` and the 2-group 7-item sidebar (`日常使用` / `設定與系統`).

## Required Reads
- `plans/baoserver_portal-frontend-runbook/design.md`
- `plans/baoserver_portal-frontend-runbook/spec.md`
- `plans/baoserver_portal-frontend-runbook/tasks.md`
- `plans/baoserver_portal-frontend-runbook/idef0.json`
- `plans/baoserver_portal-frontend-runbook/grafcet.json`

## Stop Gates In Force
- Strict CSP (`script-src 'self'`, `style-src 'self'`, zero `innerHTML`, zero inline `style=`, zero external fonts/CDNs).
- File size ceiling `<= 450` LOC across all modified/new files in `baoserver/portal/` and `baoserver/portal/static/`.
- Zero raw `deno_bin` host path leaks in HTML/JSON; zero `window.prompt`; zero hardcoded directional copy; zero `?v=33`; zero `@import`.
- Full dual-theme (`light` & `dark`) multi-viewport Playwright CDP gate (`390x844@3`, `375x667@2`, `820x1180`, `1280x800`, `1440x900`) with first-hand PNG inspection.

## Execution-Ready Checklist
- [x] IDEF0 & GRAFCET validated and rendered (`idef0.A0.svg`, `grafcet.svg`).
- [x] Milestones 1–3 decomposed with explicit `<= 450` LOC budgets.
- [x] 8 affected test files + new `test_portal_runbook_cdp.py` mapped.
