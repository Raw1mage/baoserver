# Tasks: XiaoBao Portal Frontend Runbook Compliance (Phase 2)

> Target State: `planned` | Base commit: `597031c` | Keep `#global-playback-dock` + 2-group 7-item IA | Ceiling: `<= 450` LOC/file

## Tasks

### Milestone 1 — Package A: Hygiene, Caching, Security & Interaction Safety

- [x] **M1.1** (`views_shell.py`, `app.js`): Remove CSS `@import` in `style.css`; emit flattened `<link>` tags (`style_tokens.css`, `style_base.css`, `style_studio.css`) with per-file `v=<sha12>` hashes, inject `<meta name="portal-asset-manifest">`, upgrade `serve_portal_static` to `Cache-Control: no-cache` + `ETag` (`304`), and resolve all dynamic `import()` URLs from the manifest in `app.js`, `alarms_ctrl.js`, `settings_ctrl.js`, `admin_ctrl.js`.
- [x] **M1.2** (`ytlite_admin.py`, `ytlite_coordinator.py`, `ytlite_routes.py`, `admin_page.py`, `views_pages.py`, `ytlite.js`): Redact raw `deno_bin` host filesystem path from Portal HTML and JSON responses (expose `deno_configured` boolean + `deno_ok` + `deno_version` only; keep `deno_bin` server-only in `baoserver.toml`).
- [x] **M1.3** (`agents.js`, `box_controls.js`, `global_playback_dock.js`, `*.py`, `*.js`): Replace `window.prompt` in `agents.js` with accessible inline/modal rename form; remove dead `#box-playback-deck` lookup in `box_controls.js`; audit and replace all hardcoded directional copy (`右側`, `左側`, `下方`, `上方`) with neutral copy.
- [x] **M1.4** (`portal_common.js`, `dashboard.js`, `settings_ctrl.js`, `admin_ctrl.js`, `info_ctrl.js`, `media_prefs.js`, `ytlite.js`, `box_alarms.js`, `media_channels.js`, `ytlite_curation.js`): Remove passive `.focus()` on mount and `setTimeout(() => window.scrollTo(0, 0), 0)` hijacks; upgrade `apiJson` to detect HTML / `302` / gateway `5xx` responses and surface retry / re-login UI.
- [x] **M1.V** Run Milestone 1 unit tests (`test_portal_ytlite_control.py`, `test_portal_onboarding_mqtt_ux.py`, `test_v11_agents_onboarding.py`, `test_portal_audience_ia.py`) and verify zero `?v=33`, zero `@import`, zero `deno_bin` UI/JSON leak, zero `window.prompt`, and zero directional copy.

## Milestone 2 — Package B: Full-Bleed Workspace, Dual Theme, Font Scale & Toasts

- [x] **M2.1** (`theme_preload.js`, `views_shell.py`): Add synchronous `<script src="/portal/static/theme_preload.js?v=<sha12>"></script>` in `<head>` (strict `script-src 'self'`, zero inline `<script>`, zero FOUC) reading `localStorage` `bao_theme` (`auto|light|dark`) and `bao_font_px` (`12–24`).
- [x] **M2.2** (`style_tokens.css`, `style_base.css`, `style_studio.css`): Extract all hardcoded hex colors into WCAG AA light/dark semantic CSS custom properties in `style_tokens.css`; remove `1040px` width caps (`max-width: none` full-bleed workspace, form inputs `<= 680px`), tighten flush 1px compact grids, and enforce `0px` tab-switch layout shift.
- [x] **M2.3** (`sidebar_nav.js`, `portal_toast.js`, `portal_common.js`): Add theme (`自動/淺色/深色`) and font-size (`12px–24px`) UI controls; implement non-blocking top-right auto-expiring coalescing toast stack in `portal_toast.js` and wire into `apiJson` / status feedback.
- [x] **M2.V** Verify strict CSP compliance, `<= 450` LOC per CSS/JS file, and run portal SSR/static tests (`test_portal_playlist_routes_and_flat_ia.py`, `test_v7_box_ui_api.py`).

## Milestone 3 — Package C: SVG Icons, Overflow Menus, Safety Guards, Tables & Dual-Theme CDP Gate

- [ ] **M3.1** (`portal_icons.js`, `views_shell.py`, `sidebar_nav.js`, `global_playback_dock.js`, `alarms_page.py`, `settings_page.py`, `box_controls.js`, `box_alarms_nag_ui.js`, `media_channels.js`, `ytlite_curation.js`, `ytlite_curation_preview.js`): Replace emoji/bare-text universal controls (`☰`, `📌`, `▶`, `🎧`, `▲`, `刪`, `⏰`, `💾`, `📢`, `⏹`) with `createElementNS` inline SVG icons, mirrored `aria-label`, edge-anchored hover/focus tooltips, and `>= 450ms` mobile long-press support; split `ytlite_curation.js` (`595` -> `<= 400` LOC) + `ytlite_curation_preview.js` (`<= 220` LOC).
- [ ] **M3.2** (`playback_studio.js`, `agents.js`, `users.js`, `box_alarms.js`): Fold multi-button row actions into right-pinned `…` `<details class="action-overflow">` menus (`Esc` / outside-click close + first-item focus); gate destructive track deletion (`playback_studio.js`) and alarm row deletion (`box_alarms.js`) behind `confirmModal`.
- [ ] **M3.3** (`style_base.css`, `style_studio.css`, `agents.js`, `box_alarms.js`, `media_topics.js`): Enforce `white-space: nowrap` on headers/dates/sizes, add horizontal scroll affordances & edge fades, fold secondary columns into muted sublines at `<= 640px`, and enforce `>= 44px` touch targets (`>= 52px` primary controls).
- [ ] **M3.4** (`test_portal_runbook_cdp.py`, updated test locks): Update affected unit test locks and run full Playwright Chromium CDP acceptance across `390x844` (DPR 3), `375x667` (DPR 2), `820x1180`, `1280x800`, and `1440x900` in BOTH dark and light modes + active overlays (`headerH <= 64`, `topChromeH <= 140`, `overflowX === 0`, `>= 44px` targets, `v=<sha12>`, zero console/network errors, first-hand PNG `read_file` inspection).
