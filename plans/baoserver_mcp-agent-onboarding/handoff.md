# Handoff: baoserver_mcp-agent-onboarding

## Execution Contract

- Plan package is in `implementing` state under Wave 1 (`IMP-mcp-agent-w1` + `SPEC-ui-singleview-and-br1205` + `SPEC-cmsai-collapsible-sidebar`: pure clickable sidebar with zero `.nav-group-title` headings, strict per-sidebar-item focused views via `T4b`, `BR_20261205_media-recent-videos-not-rendered` fix via `T4c`, and CMSAI-aligned collapsible full-screen sidebar via `T4d`).
- Every new/modified `.py` and `.js` file MUST stay `<= 800` LOC (`<= 550` LOC target; `media_channels.js` `<= 520` LOC; `sidebar_nav.js` `<= 180` LOC; `<= 500` LOC facades), `0` SCC cycles, `0` upward imports (`core <- edge <- providers <- agent <- portal`), zero `innerHTML`, and zero secret leaks (`scripts/replica/leak_guard.py`).
- Static cache-bust: bump `?v=18` -> `?v=19` across `views_shell.py`, `app.js`, `settings_ctrl.js`, `style.css` and register `"agents.js"` + `"sidebar_nav.js"` in `_ALLOWED_STATIC`.
- Reverse-proxy deployment note (CT 509 `edge-nginx`): configure `proxy_buffering off;` and `proxy_read_timeout 3600s;` on `location /portal/mcp`.

## Required Reads

- `plans/baoserver_mcp-agent-onboarding/idef0.json`
- `plans/baoserver_mcp-agent-onboarding/grafcet.json`
- `plans/baoserver_mcp-agent-onboarding/design.md`
- `plans/baoserver_mcp-agent-onboarding/data-schema.json`
- `plans/baoserver_mcp-agent-onboarding/test-vectors.json`

## Stop Gates In Force

- **Review Gate**: Do not start Wave 1 implementation until `★main` / `pkcs12` approves `plans/baoserver_mcp-agent-onboarding/`.
- **Web-vs-MCP Isolation Gate**: Reject any implementation that accepts cookies/`?token=` on `/portal/mcp` or `Authorization` on cookie routes.

## Execution-Ready Checklist

- [x] IDEF0 (`A0` -> `A1..A4`) and GRAFCET (`G0` + `G3`) validated and rendered to SVGs.
- [x] SQLite `v11` schema, Track A/B/C architecture, and Wave 1–4 tasks authored without scaffold markers.
- [x] `★main` / `pkcs12` approves `plans/baoserver_mcp-agent-onboarding/` and Waves 1–4 (`T1..T11`, `TV-1..TV-9`) passed all ★main verification gates (`verified`).
