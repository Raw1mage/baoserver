# Design: XiaoBao Portal Frontend Runbook Compliance Remediation (Phase 2)

> Status: `planned` | Base commit: `597031c` | Work Order: `PLAN-portal-frontend-runbook-compliance`

## Context

This specification executes Phase 2 frontend runbook compliance on top of XiaoBao Portal v2 (`597031c`), decomposed in [`idef0.json`](idef0.json) ([`idef0.A0.svg`](idef0.A0.svg)) into activities A1 (Hygiene, Caching & Interaction Safety), A2 (Full-Bleed Workspace, Dual Theme, Font Scale & Toasts), and A3 (Inline SVG Icons, Row Overflow, Tables & Dual-Theme CDP Gate), with runtime transitions in [`grafcet.json`](grafcet.json) ([`grafcet.svg`](grafcet.svg)).

## Goals / Non-Goals

### Goals
- Eliminate CSS `@import`, manual `?v=33`, `max-age=300` static caching, `deno_bin` host path leaks, `window.prompt`, dead DOM lookups, directional copy, passive `.focus()` / `setTimeout scrollTo` hijacks, and silent `apiJson` HTML/`302`/gateway failures.
- Deliver full-bleed (`max-width: none`) responsive workspace, WCAG AA light/dark dual themes, `12px–24px` user font scaling with zero-FOUC synchronous external `<head>` preload, and a non-blocking top-right auto-expiring toast stack.
- Upgrade universal controls to `createElementNS` inline SVG icons with `>= 450ms` long-press tooltips, fold row actions into `…` overflow menus, gate destructive deletes with `confirmModal`, harden wide tables with `<= 640px` mobile column folding, and pass full dual-theme multi-viewport CDP checks.

### Non-Goals / Preserved Mandates
- **Top Sticky Playback Dock Override**: `#global-playback-dock` remains anchored directly beneath `.portal-topbar` (`headerH <= 64px`, `topChromeH <= 140px`). This is an explicit user-directed override over any runbook lower-third thumb-bar preference.
- **2-Group 7-Item Sidebar & RBAC**: Keep `日常使用` / `設定與系統` and fail-closed `require_owner` (`403` before `302`) / `require_ytlite_entitled` (`403`).
- **Strict CSP & File Size**: Maintain `script-src 'self'`, `style-src 'self'`, zero `innerHTML`, zero inline `style=`, and `<= 450` LOC per file.

## Decisions

- **DD-1 (Top Dock & 7-Item IA Preservation)**: `views_shell.py` keeps `#global-playback-dock` under `.portal-topbar` and the 2-group 7-item sidebar as a user-directed override.
- **DD-2 (Flattened CSS, SHA-12 Asset Manifest & `Cache-Control: no-cache`)**: Remove `@import` in `style.css`; emit flattened `<link>` tags (`style_tokens.css`, `style_base.css`, `style_studio.css`) with per-file `?v=<sha12>`; inject `<meta name="portal-asset-manifest">` so `app.js` and controllers resolve dynamic `import()` URLs deterministically; change `serve_portal_static()` to `Cache-Control: no-cache` + `ETag` (`304`).
- **DD-3 (`deno_bin` Host Path Redaction)**: Remove `#yt-deno-bin` from `admin_page.py`, `views_pages.py`, and `ytlite.js`; omit raw `deno_bin` from Portal JSON payloads in `ytlite_routes.py` and `ytlite_coordinator.py` (expose `deno_configured: bool`, `deno_ok`, `deno_version` only); keep `deno_bin` server-only in `baoserver.toml`.
- **DD-4 (Prompt, Dead Lookup, Directional Copy & Focus/Scroll Safety)**: Replace `window.prompt` in `agents.js` with an accessible inline/modal rename dialog; remove dead `#box-playback-deck` lookup in `box_controls.js`; neutralize all `右側`/`左側`/`下方`/`上方` copy across `.py`/`.js`; remove passive `.focus()` on mount (`dashboard.js`, `settings_ctrl.js`, `box_alarms.js`, `media_channels.js`, `ytlite_curation.js`) and `setTimeout(() => window.scrollTo(0, 0), 0)` hijacks (`ytlite.js`, `media_prefs.js`, `info_ctrl.js`, `settings_ctrl.js`, `admin_ctrl.js`).
- **DD-5 (`apiJson` Gateway & Re-Auth Guard)**: Upgrade `apiJson` in `portal_common.js` to validate `Content-Type: application/json`, detect `resp.redirected` / HTML login or `502`/`503`/`504` gateway errors, and surface a retry / re-login toast (`PORTAL_AUTH_EXPIRED` / `PORTAL_GATEWAY_HTML`).
- **DD-6 (Full-Bleed Workspace, Dual Theme WCAG AA & `12px–24px` Font Scale)**: Remove `1040px` caps (`max-width: none`, form inputs `<= 680px`); extract all hardcoded hex colors into `style_tokens.css` (`:root`, `[data-theme="dark"]`, `@media (prefers-color-scheme: dark)`); load `theme_preload.js` synchronously in `<head>` (external script, zero FOUC) reading `localStorage` `bao_theme` & `bao_font_px`.
- **DD-7 (Top-Right Toast Stack)**: Add `portal_toast.js` (`#portal-toast-stack`, `4000ms` auto-expire, transient coalescing, optional `重試` / `重新登入` action).
- **DD-8 (Inline SVG Icons, Long-Press Tooltips, `…` Overflow Menus & Destructive Safety)**: Add `portal_icons.js` (`createElementNS` SVG factory, hover/focus/`>= 450ms` long-press tooltips, `Esc`/outside-click `…` overflow controller); replace all emoji/bare-text controls (`☰`, `📌`, `▶`, `🎧`, `▲`, `刪`, `⏰`, `💾`, `📢`, `⏹`); fold row actions (`playback_studio.js`, `agents.js`, `users.js`) into `…` `<details class="action-overflow">`; gate track/alarm deletion behind `confirmModal`.
- **DD-9 (Wide-Table Ergonomics, Mobile Folding & Dual-Theme CDP Gate)**: Enforce `white-space: nowrap` on headers/dates/sizes, horizontal scroll affordances, `<= 640px` mobile column folding, `>= 44px` touch targets, and full Playwright Chromium CDP verification across `390x844` (DPR 3), `375x667` (DPR 2), `820x1180`, `1280x800`, and `1440x900` in BOTH dark and light modes.

## Risks / Trade-offs

- **Existing Test Locks**: 8 existing test files assert `?v=33`, `style.css` `@import`, or `window.prompt`; updating them in Milestone 1/3 is planned explicitly so no test lock drifts silently.
- **LOC Ceiling (`<= 450` LOC)**: `ytlite_curation.js` (595 LOC), `box_alarms.js` (469 LOC), `box_controls.js` (466 LOC), `media_channels.js` (458 LOC), and `portal_common.js` (451 LOC) currently exceed 450 LOC; extracting `ytlite_curation_preview.js`, `portal_toast.js`, and `portal_icons.js` brings every modified file strictly under `<= 450` LOC.

## Critical Files

| File | Responsibility | Target LOC |
| --- | --- | --- |
| `baoserver/portal/views_shell.py` | Flattened CSS `<link>`, `sha12` manifest, `no-cache` + `ETag`, SVG shell controls | `<= 380` |
| `baoserver/portal/ytlite_routes.py` | Redact `deno_bin` from JSON payloads; preserve RBAC | `<= 310` |
| `baoserver/portal/static/theme_preload.js` | **NEW**: Zero-FOUC `<head>` theme & font (`12–24px`) preload | `<= 60` |
| `baoserver/portal/static/style_tokens.css` | **NEW**: WCAG AA light/dark CSS tokens & `--font-size-base` | `<= 160` |
| `baoserver/portal/static/style_base.css` | Full-bleed (`max-width: none`), token-only styles, toast & tooltip CSS | `<= 380` |
| `baoserver/portal/static/style_studio.css` | Token-only compact grids, table nowrap & `<= 640px` folding | `<= 200` |
| `baoserver/portal/static/portal_toast.js` | **NEW**: Top-right auto-expiring coalescing toast stack | `<= 110` |
| `baoserver/portal/static/portal_icons.js` | **NEW**: Inline SVG factory, long-press tooltips, `…` overflow controller | `<= 160` |
| `baoserver/portal/static/portal_common.js` | Gateway/302-safe `apiJson`, `assetUrl`, `confirmModal` | `<= 420` |
| `baoserver/portal/static/app.js` | Manifest-driven dynamic `import()` & dock mount | `<= 180` |
| `baoserver/portal/static/ytlite_curation_preview.js` | **NEW**: Extracted browser preview & SVG action rows | `<= 220` |
| `baoserver/portal/static/playback_studio.js` | SVG icons, `…` overflow, `confirmModal` track delete | `<= 400` |
| `baoserver/portal/static/agents.js` | Inline/modal rename (no `window.prompt`), `…` overflow, table folding | `<= 440` |
| `baoserver/portal/static/box_alarms.js` | `confirmModal` alarm delete, no passive focus, neutral copy, table folding | `<= 430` |
