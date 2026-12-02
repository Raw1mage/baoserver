# Handoff: baoserver_web-portal

## Execution Contract

- Deliver `baoserver/web-portal` incrementally across Phase 1 (Single-Owner LAN MVP), Phase 2 (Multi-User Membership, 6-Digit Voice Pairing & Encrypted BYOK Isolation), and Phase 3 (Layer A Outbound Companion Control + Layer B One-Click Revival Wizard & `/asr/api/v1/policy`).
- Implementation must conform strictly to `idef0.json` (`A1..A6` `module_contract`), `grafcet.json`, `data-schema.json`, `errors.md` Outcome Codomain, and security invariants in `spec.md` (`HttpOnly+SameSite+Secure`, CSRF, zero IDOR, AES-256-GCM BYOK, D-13 fail-closed quota).
- Done for each phase requires all phase unit/integration tests passing against `test-vectors.json`, zero `leak_guard.py` hits, and runtime health verified without regressing the `12000` ms `h2asr`/`nlu` latency path.

## Required Reads

- `plans/baoserver_web-portal/idef0.json` and `plans/baoserver_web-portal/grafcet.json`
- `plans/baoserver_web-portal/design.md` (especially `DD-1..DD-8` and Open Questions)
- `plans/baoserver_web-portal/data-schema.json` and `plans/baoserver_web-portal/errors.md`
- `plans/baoserver/design.md` (D-13 credential boundary, voice protocol, latency budget)
- `baoserver/core/config.py`, `baoserver/edge/h2asr.py`, `baoserver/edge/nlu.py`, `docs/device-access.md`

## Stop Gates In Force

- **DD-8 User Alignment Gate**: Pause before starting Phase 1 implementation until `pkcs12` resolves the 4 open questions in `design.md` (`DD-8`: portal port/SNI reverse proxy, frontend stack, registration/hash policy, and Phase 3 Companion packaging).
- **D-13 Quota Boundary Gate**: Never allow any multi-tenant/public account code path to invoke host `cmsgw` (`pinned_account_id`) without explicit `host_quota_entitled = true`.
- **G-DEV Gate**: Any physical speaker write during Phase 3 (`bao-companion` install, Wizard test on `192.168.50.64`) requires explicit user authorization and an `docs/device-access.md` §3 ledger entry.
- **Dependency Gate**: Run `scan_dependencies` before adding any third-party Python or JS dependency (prefer Python 3.12 stdlib where feasible).
- **Zone Gate**: Never run `git commit` or `plan_graduate` autonomously.

## Execution-Ready Checklist

- [x] `idef0.json` (`A1..A6`) and `grafcet.json` validated cleanly by `specbase_diagram_validate` and rendered to SVGs (`idef0.A0.svg`, `grafcet.svg`, `grafcet.S1.svg`, `grafcet.S2.svg`).
- [x] Outcome Codomain for every module `A1..A6` explicitly declared in `errors.md`.
- [x] Security vectors (`TV-1..TV-8`) covering IDOR, CSRF, pairing hijack, D-13 BYOK isolation, opt-out history, NAT push, and wizard rollback captured in `test-vectors.json`.
- [ ] User alignment obtained on `design.md` `DD-8` Open Questions prior to Phase 1 dispatch.
