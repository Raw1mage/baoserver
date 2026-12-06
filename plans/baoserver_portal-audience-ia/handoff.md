# Handoff: baoserver_portal-audience-ia

## Execution Contract
1. Follow `idef0.json` (`A1`–`A4`) and `design.md` (`DD-1`–`DD-4`).
2. Keep every file `<= 800` LOC, zero `innerHTML`, zero inline `style=`, and synchronize `?v=32` across `views_shell.py` and `app.js`.
3. Do NOT drop fail-closed `require_owner` (403) on `/portal/users`, `/portal/ytlite`, `/portal/info?section=media`, or admin APIs; add `require_ytlite_entitled` to `media_prefs_routes.py` live search/resolve/preview endpoints.

## Required Reads
- `plans/baoserver_portal-audience-ia/design.md`
- `plans/baoserver_portal-audience-ia/data-schema.json`
- `plans/baoserver_portal-audience-ia/tasks.md`
- `baoserver/portal/views_shell.py`
- `baoserver/portal/settings_page.py`
- `baoserver/portal/static/sidebar_nav.js`
- `baoserver/portal/static/app.js`

## Stop Gates In Force
- Stop if any operational page (`/portal/`, `/portal/remote`, `/portal/media`, `/portal/settings`) still renders `#routing-card`, `#mqtt-status-meta`, or P50/P95 `<details>` at page top.
- Stop if `/portal/media#playlists` renders `#studio-omni-mount` or shared cache `📌` button, or `/portal/ytlite` renders `#ytlite-curation-card`.
- Stop if Playwright reports `overflowX > 0` or `headerH > 64`.

## Execution-Ready Checklist
- [x] IDEF0 & GRAFCET diagrams validated and rendered (`idef0.A0.svg`, `grafcet.svg`)
- [x] Existing Portal LOCs, entitlement parity gap (`media_prefs_routes.py`), and test locks audited
- [x] Three-audience route map and role isolation matrix defined
