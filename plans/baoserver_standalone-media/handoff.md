# Handoff: baoserver_standalone-media

## Execution Contract

- Deliver `A1..A5` across `baoserver/core/config.py`, `baoserver/portal/*`, `baoserver/providers/media/*`, `baoserver/agent/*`, `baoserver/edge/nlu.py`, and `baoserver/main.py` strictly adhering to the IDEF0/GRAFCET boundaries, `split: baoserver/portal/web_app.py` (`web_app.py < 900 LOC`), SQLite `v6` schema, RFC 9110 `range_proxy.py` invariants, and fail-closed security contracts in `spec.md` & `data-schema.json`.
- Done is defined by 100% pass across all new and existing unit tests (`test_portal_proxy_split.py`, `test_v6_users_media_prefs.py`, `test_standalone_media_core.py`, `test_personalized_voice_media.py`), `python3 scripts/replica/leak_guard.py` (0 hits), `plan-validate.ts --placeholders block` (PASS, 0 blockers), and post-impl readiness for CT 510 `yt-dlp`+`deno` provisioning and `wuyangadmin` CT 509 nginx rollout.

## Required Reads

- `plans/baoserver_standalone-media/idef0.json` and `plans/baoserver_standalone-media/grafcet.json`
- `plans/baoserver_standalone-media/design.md`, `spec.md`, `data-schema.json`, `errors.md`, `test-vectors.json`
- Existing `baoserver` modules before editing: `baoserver/core/config.py`, `baoserver/portal/{sessions.py,web_app.py,db.py,auth.py,runtime.py,ytlite_admin.py,ytlite_coordinator.py,ytlite_routes.py}`, `baoserver/providers/media/ytlite.py`, `baoserver/agent/{ytlite_tool.py,llm_direct.py}`, `baoserver/edge/nlu.py`, `baoserver/main.py`

## Stop Gates In Force

- **Sign-Off Gate (`DD-1..DD-3`)**: Do NOT edit product code (`baoserver/`, `scripts/`, `server/`) until `pkcs12` signs off `DD-1` (`engine_mode` default), `DD-2` (anti-bot contingency), and `DD-3` (`/portal/media` tab vs `/portal/settings` placement) in `design.md` and dispatches an implementation work order.
- **No Unapproved Side-Effects**: Zero mutations to CT 510, CT 105, CT 509, speaker (`192.168.50.64`), foreign repos (`ytlite`, `wuyangadmin`), `git commit`, or `plan_graduate` without explicit authorization.
- **Cross-Repo Rollout Companion (`wuyangadmin`)**: Dispatch `[BRNS-DISPATCH]` to `wuyangadmin` for CT 509 `edge-nginx` vhost (`baoserver.example.com` -> `http://192.168.50.12:8443`, Let's Encrypt HTTP-01, `client_max_body_size 2m`, auth `limit_req`, host-only HSTS) only during approved deployment.
- **CT 510 Runtime Prereqs (Deployment Phase)**: Install `yt-dlp>=2026.11.23` inside `/opt/baoserver/venv` and deploy single static binary `/usr/local/bin/deno` (`chmod 0755`, verify `deno --version` & `python3 -c 'import yt_dlp'`) alongside `baoserver.toml` updates.

## Execution-Ready Checklist

- [ ] `DD-1..DD-3` decisions locked by `pkcs12` in `design.md`
- [ ] `idef0.json` and `grafcet.json` validated (`canonical`, 0 errors) and SVGs rendered cleanly
- [ ] `plan-validate.ts plans/baoserver_standalone-media --placeholders block` passes with 0 blockers
- [ ] `specbase_plan_check` returns `ready: true` with `moduleContract.blockers = []`
