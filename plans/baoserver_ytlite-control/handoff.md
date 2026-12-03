# Handoff: baoserver/ytlite-control

## Execution Contract

Implement the `baoserver` **Owner-Only Web Portal `ytlite` External Media Control Plane** on top of commit `5da4d21` (`schema_migrations v4`) strictly per `idef0.json` (`A1..A5`), `grafcet.json` (`S0..S2`), `data-schema.json`, `errors.md`, and locked `DD-*` rulings:
- Deliver `owner`-only `/portal/ytlite` management UI and `/api/portal/admin/ytlite/*` APIs (403 `PORTAL_OWNER_REQUIRED` for `member`, CSRF + probe rate-limit enforced, zero `innerHTML`).
- Deliver SQLite `v4 -> v5` migration (`ytlite_settings`, `ytlite_audit_log`), layered TOML+SQLite precedence, SSRF metadata-host blocking, strict numeric bounds, and `ByokCrypto` AES-256-GCM service token storage without plaintext exposure.
- Deliver zero-restart atomic hot-reload across `YtliteClient`, `MediaQueueManager`, `/ainirobot/yt/<token>.m4a`, `llm_direct.py`, and `nlu.py`, plus `member_access` enforcement, live connectivity probing, runtime telemetry, and per-device queue clearing.
- Preserve 100% compatibility when `[portal].enabled = false` and never touch CT 105 (`ytlite`) or physical speaker (`192.168.50.64`).

## Required Reads

- `plans/baoserver_ytlite-control/idef0.json` & `grafcet.json` — Functional code map (`A1..A5`) and runtime state machine.
- `plans/baoserver_ytlite-control/design.md` & `data-schema.json` — Architectural topology, `DD-1..DD-7`, SQLite `v5` tables & DTO schemas.
- `plans/baoserver_ytlite-control/errors.md` & `test-vectors.json` — Outcome codomain, error codes, and acceptance vectors `TV-1..TV-10`.
- Existing repo targets: `baoserver/core/config.py`, `baoserver/providers/media/ytlite.py`, `baoserver/core/media_queue.py`, `baoserver/main.py`, `baoserver/agent/llm_direct.py`, `baoserver/edge/nlu.py`, `baoserver/portal/db.py`, `baoserver/portal/crypto.py`, `baoserver/portal/runtime.py`, `baoserver/portal/web_app.py`, `baoserver/portal/static/app.js`.

## Stop Gates In Force

- **Gate 1 — Pre-Implementation Decision Lock (`DD-1`, `DD-2`, `DD-3`)**: Do NOT begin editing `baoserver/` source code until `pkcs12` confirms:
  1. `DD-1`: Default `member_access` policy (`"owner_only"` vs `"all_users"`).
  2. `DD-2`: Canonical admin API path prefix (`/api/portal/admin/ytlite/*` vs `/api/portal/ytlite/*`).
  3. `DD-3`: Active queue behavior on `enabled -> false` & default probe stream `HEAD` check toggle.
- **Gate 2 — Secret & Safety Red Lines**: Zero plaintext token logging/readback (`_scrub_secret` mandatory), zero SSRF bypass (`_is_blocked_metadata_host`), zero `git commit`, zero CT 105 / CT 510 / speaker side effects during local implementation.

## Execution-Ready Checklist

- [ ] `DD-1`, `DD-2`, and `DD-3` locked by `pkcs12` and recorded in `design.md`
- [ ] Local working tree verified clean at base commit (`5da4d21` + plan artifacts only) with `python3 -m unittest discover -s baoserver/tests` passing before edits
- [ ] Verification gates (`unittest`, `node --check baoserver/portal/static/app.js`, `check_vectors.py --server baoserver`, `leak_guard.py`) confirmed ready to run after each phase
