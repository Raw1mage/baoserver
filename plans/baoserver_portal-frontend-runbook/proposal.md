# Proposal: XiaoBao Portal Frontend Runbook Compliance Remediation (Phase 2)

> Status: `proposed` | Base commit: `597031c` | Work Order: `PLAN-portal-frontend-runbook-compliance`

## Why

Following the deployment of XiaoBao Portal v2 (`597031c`, introducing the sticky global top playback dock `#global-playback-dock` and the consolidated 2-group 7-item sidebar), a frontend engineering runbook audit identified hygiene, security, visual-ergonomics, and interaction-safety gaps across `baoserver/portal/` and `baoserver/portal/static/`:
- `style.css` uses CSS `@import`, asset cache busting uses manual `?v=33`, and `serve_portal_static` sends `Cache-Control: public, max-age=300`.
- `deno_bin` (`"/usr/local/bin/deno"`) leaks host filesystem paths into `/portal/admin#ytlite`, `/portal/info#media`, `ytlite_admin.py`, and `ytlite_coordinator.py` JSON responses.
- `agents.js` uses blocking `window.prompt(...)`; `box_controls.js` retains a dead `#box-playback-deck` lookup; `.py`/`.js` files contain hardcoded directional copy (`右側`, `左側`, `下方`, `上方`); route/tab mounts trigger passive `.focus()` and `setTimeout(() => window.scrollTo(0, 0), 0)` hijacks; `apiJson` swallows non-JSON HTML/`302`/gateway responses.
- Fixed `1040px` container caps, hardcoded hex colors, lack of dark/light dual themes and `12px–24px` font scaling, missing non-blocking toasts, emoji universal controls, missing `…` row overflow menus, unconfirmed destructive row deletes, and missing wide-table mobile column folding reduce usability and fail runbook gates.

## What Changes

1. **Package A (Hygiene, Caching, Security & Interaction Safety)**:
   - Ban CSS `@import`, emit flattened `<link>` tags (`style_tokens.css`, `style_base.css`, `style_studio.css`) with per-file `v=<sha12>` content-hash manifest, and serve `Cache-Control: no-cache` + `ETag` (`304`).
   - Redact raw `deno_bin` host paths from Portal HTML & JSON payloads (expose `deno_configured` boolean + `deno_ok` + `deno_version` only).
   - Replace `window.prompt` in `agents.js` with accessible inline/modal rename form; remove dead `#box-playback-deck` lookup; neutralize all directional copy; remove passive `.focus()` and `setTimeout scrollTo` hijacks; upgrade `apiJson` to detect HTML/`302`/gateway `5xx` with retry / re-login UI.
2. **Package B (Full-Bleed Workspace, Dual Theme, Font Scale & Toasts)**:
   - Remove `1040px` container caps (`max-width: none` full-bleed workspace, form controls `<= 680px`); refactor all CSS to semantic WCAG AA light/dark tokens (`style_tokens.css`).
   - Add synchronous external `<head>` preload (`theme_preload.js`, zero inline script, zero FOUC) for theme (`auto|light|dark`) and font-size (`12px–24px`).
   - Add non-blocking top-right auto-expiring coalescing toast stack (`portal_toast.js`).
3. **Package C (SVG Icons, Overflow Menus, Safety Guards, Tables & CDP Gate)**:
   - Replace emoji/bare-text universal controls with `createElementNS` inline SVG icons (`portal_icons.js`), `aria-label`, hover/focus tooltips, and `>= 450ms` mobile long-press tooltips.
   - Fold row actions (`playback_studio.js`, `agents.js`, `users.js`) into `…` `<details class="action-overflow">` menus; gate track/alarm deletion behind `confirmModal`.
   - Enforce `white-space: nowrap` on table headers/dates/sizes, horizontal scroll affordances, `<= 640px` mobile column folding, and run full Playwright Chromium CDP verification across `390x844`, `375x667`, `820x1180`, `1280x800`, and `1440x900` in both dark and light modes.

## Capabilities

- **KEEP** `#global-playback-dock` directly under `.portal-topbar` (collapsed compact single row + expanded queue/cast & TTS panel; zero duplicate playback UI).
- **KEEP** consolidated 2-group 7-item sidebar (`日常使用` / `設定與系統`), canonical route map, fail-closed `require_owner` (`403` before `302`) and `require_ytlite_entitled` (`403`).
- **KEEP** strict CSP (`script-src 'self'`, `style-src 'self'`, zero `innerHTML`, zero inline `style=`, zero external fonts/CDNs) and `<= 450` LOC per file.

## Impact

- `baoserver/portal/`: `views_shell.py`, `admin_page.py`, `views_pages.py`, `settings_page.py`, `alarms_page.py`, `ytlite_routes.py`, `ytlite_coordinator.py`, `ytlite_admin.py` (within `<= 450` LOC ceiling for all modified files; `ytlite_admin.py` only minimal redaction).
- `baoserver/portal/static/`: `style_tokens.css`, `theme_preload.js`, `portal_toast.js`, `portal_icons.js`, `ytlite_curation_preview.js` (new), plus hardened existing `.js` / `.css` modules (each `<= 450` LOC).
- `baoserver/tests/`: Update 8 existing Portal test files for `v=<sha12>` manifest / flattened CSS / `deno_bin` redaction / no `window.prompt`, and add `test_portal_runbook_cdp.py`.
