# Handoff: AI Vault <=3-Field Separated UI & Vertex AI Google OAuth

## Execution Contract

- **Plan Package**: `plans/baoserver_ai-vault-oauth-ux/` (target state: `planned`)
- **IDEF0 / GRAFCET**: [idef0.json](idef0.json), [idef0.A0.svg](idef0.A0.svg), [grafcet.json](grafcet.json), [grafcet.svg](grafcet.svg), [grafcet.S1.svg](grafcet.S1.svg)
- **Milestones**:
  - **M1**: Backend `[portal.google_oauth]` config, SQLite v14 `oauth_states` migration, `vertex_oauth` vault + OAuth endpoints, LLM/TTS execution + cache key isolation, and unit tests.
  - **M2**: Separated `<= 3` field per-pipeline UI (`settings_page.py`, `credentials.js`, `settings_ctrl.js`, `style_base.css`), in-place `編輯` UI for all slots, test lock updates, and Playwright/CDP visual QA (`390x844` & `1280x800`).
  - **M3**: Operator GCP OAuth Client setup on CT 510 (`/etc/baoserver/google-oauth-client-secret` + `baoserver.toml`), deploy, live OAuth verification, and closure of `issues/BR_20261212_visual_feedback.md`.

## Required Reads

- `plans/baoserver_ai-vault-oauth-ux/design.md`
- `plans/baoserver_ai-vault-oauth-ux/tasks.md`
- `plans/baoserver_ai-vault-oauth-ux/errors.md`
- `issues/BR_20261212_visual_feedback.md`
- `baoserver/portal/crypto.py`, `baoserver/portal/vault_types.py`, `baoserver/portal/credentials_routes.py`
- `baoserver/portal/settings_page.py`, `baoserver/portal/static/credentials.js`

## Stop Gates In Force

1. **Multi-tenant zero-leak**: Never embed user OAuth tokens or secrets in host defaults; enforce `user_id` ownership on `oauth_states` and `user_credentials`.
2. **Fail-closed OAuth & refresh**: Unconfigured `[portal.google_oauth]` returns `OAUTH_NOT_CONFIGURED` (503); `invalid_grant` raises `OAUTH_TOKEN_REVOKED` (401) with zero silent fallback.
3. **UI Field Budget & CSP**: Each primary pipeline tab MUST expose `<= 3` visible inputs; zero inline `style=` or `innerHTML`; `overflowX === 0` at `390x844` and `1280x800`.
4. **No secret in git**: `client_secret_file` lives at `/etc/baoserver/google-oauth-client-secret` (`0640`) on CT 510 only.

## Execution-Ready Checklist

- [x] IDEF0 (`A0`) and GRAFCET (`G0` / `S1`) validated and rendered via drawmiat
- [x] `proposal.md`, `spec.md`, `design.md`, `tasks.md`, `data-schema.json`, `errors.md`, `observability.md`, `sequence.json`, `test-vectors.json`, `handoff.md` authored with zero placeholders
- [ ] M1 Backend OAuth + Vault + LLM/TTS + unit tests implemented & passing
- [ ] M2 Portal separated UI + in-place edit + Playwright/CDP QA passing
- [ ] M3 CT 510 GCP OAuth configured, deployed, live-verified, and BR closed
