# Handoff: baoserver_portal-audience-ia

## Execution Contract
1. Follow `idef0.json` (`A1`–`A4`) and `design.md` (`DD-1`–`DD-4`).
2. Strictly enforce:
   - Single global top sticky `#global-playback-dock` (zero `#playback-mini-player`, zero `#box-playback-deck`, zero sub-page playback/queue UI).
   - 2-group sidebar (`日常使用` / `設定與系統`, max 7 items for owner).
   - Mobile Chrome Budget (`headerH <= 64`, `topChromeH <= 140` at `390x844` and `375x667`, `overflowX === 0`, touch targets `>= 44px`).
   - CSP compliance (`zero innerHTML`, `zero inline style=`, `?v=33`).
3. Enforce `require_owner` (403) BEFORE any redirect on `/portal/admin`, `/portal/users`, `/portal/ytlite`, `/portal/info?section=media`, and `require_ytlite_entitled` on YouTube queue/cast & `media_prefs_routes.py` live search/resolve/preview.

## Required Reads
- `plans/baoserver_portal-audience-ia/design.md`
- `plans/baoserver_portal-audience-ia/data-schema.json`
- `plans/baoserver_portal-audience-ia/tasks.md`
- `baoserver/portal/views_shell.py`
- `baoserver/portal/web_app.py`
- `baoserver/portal/static/playback_player.js`
- `baoserver/portal/static/box_playback_deck.js`

## Stop Gates In Force
- Stop if `topChromeH > 140px` or `headerH > 64px` or `overflowX > 0` at `390x844` / `375x667`.
- Stop if any sub-page embeds duplicate playback/queue/TTS controls outside `#global-playback-dock`.
- Stop if any file exceeds `800` LOC.

## Execution-Ready Checklist
- [x] IDEF0 & GRAFCET v2 diagrams validated and rendered (`idef0.A0.svg`, `grafcet.svg`)
- [x] Existing `?v=32` (`b9b4068`) files and all 10 affected test files audited
- [x] Mobile Chrome Budget & entitlement parity requirements specified
