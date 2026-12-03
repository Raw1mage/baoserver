# Handoff: baoserver/unified-membership

## Execution Contract

Implement the `baoserver` **Public Ingress (`https://baoserver.example.com/`) & Unified Membership/SSO Control Plane** on top of commit `9bfa2e8` (`schema_migrations v5`) strictly per `idef0.json` (`A1..A5`), `grafcet.json` (`S0..S3`), `data-schema.json`, `errors.md`, `design.md` (`DD-1..DD-9`), and signed-off `DD-1..DD-5`:
- Deliver `baoserver/portal/proxy.py` (trusted proxy peer verification for `192.168.50.89`, rightmost-XFF resolution, Host-Only `__Host-` Secure cookies, dual-mode LAN/public origin handling, and safe `?next=` redirect validation).
- Deliver SQLite `v5 -> v6` migration (`users.ytlite_entitled`, `oauth_clients`, `oauth_auth_codes`, `idp_signing_keys`) + owner-only `/portal/users` UI & `/api/portal/admin/users/*` REST APIs (`users_routes.py`, `static/users.js`) preserving `QuotaGuard` D-13 BYOK isolation.
- Deliver Ed25519 JWKS/JWT cryptography (`baoserver/portal/idp_crypto.py` via existing `cryptography` package — zero new pip dependencies) and OAuth2 Authorization Code + `S256` PKCE provider endpoints (`baoserver/portal/oauth_routes.py`) with atomic single-use `code` consumption over CT 105 <-> CT 510 LAN back-channel.
- Extend `ytlite` voice policy (`resolve_turn_ytlite_policy` / `YtliteRuntimeCoordinator` / `YtliteClient`) with `member_access = "unified_membership"` and 60s signed `X-Bao-User-Token` propagation on `/api/audio/*`.

## Required Reads

- `plans/baoserver_unified-membership/idef0.json` & `grafcet.json` — Functional code map (`A1..A5`) and runtime state machine (`S0..S3`).
- `plans/baoserver_unified-membership/design.md` & `data-schema.json` — `DD-1..DD-9`, SQLite `v6` schema, `BaoIdTokenClaims`, and cross-repo contracts (`ytlite` & `wuyangadmin`).
- `plans/baoserver_unified-membership/errors.md` & `test-vectors.json` — Outcome codomain, `OAUTH_*` / `PORTAL_*` error codes, and acceptance vectors `TV-1..TV-10`.
- Existing codebase touchpoints: `baoserver/core/config.py`, `baoserver/portal/{db.py,auth.py,sessions.py,crypto.py,web_app.py,runtime.py,ytlite_admin.py,ytlite_coordinator.py}`, `baoserver/agent/ytlite_tool.py`, `baoserver/providers/media/ytlite.py`.

## Stop Gates In Force

- **Gate 1 — Pre-Implementation Decision Lock (`DD-1..DD-5`)**: Do NOT begin editing `baoserver/` source code until `pkcs12` confirms:
  1. `DD-1`: Host-Only cookies + OAuth2 PKCE + Ed25519 JWKS vs `Domain=.example.com`.
  2. `DD-2`: `ytlite.example.com` anonymous search/playback + login for prefs/downloads/AI Studio vs full login gate.
  3. `DD-3`: Decoupled optional per-user linked Google YouTube OAuth vs pure anonymous Invidious only.
  4. `DD-4`: Dual-mode `https://baoserver.example.com` + LAN `192.168.50.12:8443` fallback vs HTTPS-only.
  5. `DD-5`: Default `ytlite_entitled` (`1` vs `0`) on newly invited `member` registrations.
- **Gate 2 — Security & Cross-Repo Red Lines**: Never emit `Domain=.example.com`; never trust `X-Forwarded-*` outside `trusted_proxy_ips`; never print secrets/private keys; never expose `:80/:443/:8003/:8888/:8121/:8200-8202`; coordinate `ytlite` (`ff66f10`) and `wuyangadmin` (CT 509) via explicit BRNS work orders only after `baoserver` IdP lands.

## Execution-Ready Checklist

- [ ] `DD-1..DD-5` signed off by `pkcs12` and locked in `design.md`
- [ ] Local working tree verified clean atop commit `9bfa2e8` (`python3 -m unittest discover -s baoserver/tests` passing before edits)
- [ ] All modules stay modular (`< 1000` LOC each) with zero new third-party Python dependencies (`cryptography` Ed25519 reused)
- [ ] Verification gates (`unittest`, `node --check`, `scripts/replica/check_vectors.py --server baoserver`, `scripts/replica/leak_guard.py`) ready to run after every phase
