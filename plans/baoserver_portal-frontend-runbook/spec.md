# Specification: XiaoBao Portal Frontend Runbook Compliance (Phase 2)

## Purpose

Remediate XiaoBao Portal frontend hygiene, caching, security, visual ergonomics, and interaction-safety gaps on top of `597031c` while preserving `#global-playback-dock`, the 2-group 7-item sidebar, fail-closed RBAC, strict CSP, and `<= 450` LOC per file.

## Requirements

### Requirement: Package A Hygiene, Caching & Interaction Safety (A1)
- `views_shell.py` MUST NOT serve `@import`-based CSS. `<head>` MUST include flattened `<link rel="stylesheet">` tags for `style_tokens.css`, `style_base.css`, and `style_studio.css` with per-file `?v=<sha12>`, plus `<meta name="portal-asset-manifest" content="...">` containing `sha256[:12]` hashes for every allow-listed static asset. `serve_portal_static()` MUST return `Cache-Control: no-cache` and `ETag` (`304 Not Modified` on `If-None-Match`).
- Portal HTML (`/portal/admin#ytlite`, `/portal/info#media`) and JSON responses (`/api/portal/admin/ytlite/config`, `/status`) MUST NOT expose raw `deno_bin` filesystem paths; expose `deno_configured: bool`, `deno_ok: bool`, `deno_version: str` instead.
- Zero `window.prompt` calls, zero `#box-playback-deck` dead lookups, zero hardcoded directional copy (`右側`, `左側`, `下方`, `上方`), zero passive `.focus()` on mount, and zero `setTimeout(() => window.scrollTo(0, 0), 0)` hijacks.
- `apiJson` MUST inspect response `Content-Type` and redirect/status state, throwing structured errors (`PORTAL_AUTH_EXPIRED`, `PORTAL_GATEWAY_HTML`) and surfacing non-blocking retry/re-login feedback.

#### Scenario: Static Asset Cache & Manifest Verification
- **WHEN** an authenticated browser requests `/portal/` and `/portal/static/style_base.css`
- **THEN** the HTML contains flattened CSS `<link>` tags with `?v=<sha12>`, `theme_preload.js` in `<head>`, `meta[name="portal-asset-manifest"]`, zero `?v=33`, zero `@import`, and `serve_portal_static` responds with `Cache-Control: no-cache` and `ETag`.

### Requirement: Package B Full-Bleed, Dual Theme, Font Scale & Toast (A2)
- `.container` and `.topbar-inner` MUST use `max-width: none` with fluid padding; form controls inside grids cap at `<= 680px`; tab switching MUST produce `0px` horizontal/vertical layout shift.
- `theme_preload.js` MUST load synchronously in `<head>` (strict `script-src 'self'`, zero inline `<script>`, zero FOUC), applying `localStorage` `bao_theme` (`auto|light|dark`) and `bao_font_px` (`12–24`). All CSS colors MUST resolve through `style_tokens.css` custom properties meeting WCAG AA contrast in both light and dark modes.
- `portal_toast.js` MUST render non-blocking top-right auto-expiring coalescing toasts.

#### Scenario: Zero-FOUC Dual Theme & Font Scale Preload
- **WHEN** `localStorage.bao_theme = "dark"` and `localStorage.bao_font_px = "20"` are set before loading `/portal/`
- **THEN** `theme_preload.js` applies `data-theme="dark"` and `--font-size-base: 20px` synchronously before first paint under strict `script-src 'self'`.

### Requirement: Package C SVG Icons, Overflow Menus, Safety Guards & CDP Gate (A3)
- Universal controls MUST use `createElementNS` inline SVGs with `aria-label`, edge-anchored hover/focus tooltips, and `>= 450ms` mobile long-press tooltips.
- Multi-action rows (`playback_studio.js`, `agents.js`, `users.js`) MUST fold secondary actions into `…` `<details class="action-overflow">` (`Esc`/outside-click close); destructive track and alarm deletes MUST require `confirmModal` confirmation.
- Wide tables MUST enforce `white-space: nowrap` on headers/dates/sizes, horizontal scroll affordances, and `<= 640px` column folding.

#### Scenario: Dual-Theme Multi-Viewport CDP Gate
- **WHEN** Playwright Chromium CDP inspects all 7 canonical routes across `390x844@3`, `375x667@2`, `820x1180`, `1280x800`, and `1440x900` in both light and dark modes
- **THEN** `headerH <= 64`, `topChromeH <= 140`, `overflowX === 0`, touch targets `>= 44px`, active overlays render cleanly, and zero console/network errors occur.

## Acceptance Checks
1. `plan-validate.ts plans/baoserver_portal-frontend-runbook --target-state planned --placeholders block` passes with 0 blockers.
2. Unit tests pass for flattened CSS, `no-cache` + `sha12` manifest, `deno_bin` redaction, no `window.prompt`, no directional copy, and `confirmModal` destructive gating.
3. Playwright Chromium CDP suite passes across all 5 viewports in both light and dark modes with first-hand PNG inspection.
