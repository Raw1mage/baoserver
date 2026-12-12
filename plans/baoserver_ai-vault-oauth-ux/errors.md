# Error Catalogue: AI Vault <=3-Field Separated UI & Vertex AI Google OAuth

## Error Catalogue

| Error Code | HTTP | Meaning | Caller Recovery |
|---|---|---|---|
| `OAUTH_NOT_CONFIGURED` | 503 | `[portal.google_oauth]` disabled or missing `client_id` / `client_secret_file` | Operator configures `[portal.google_oauth]` in `/etc/baoserver/baoserver.toml`; UI disables OAuth button with setup hint |
| `OAUTH_STATE_INVALID` | 400 / 403 | Unknown, already-used, cross-user `state`, or `slot_id` owned by another user on `/start` or `/callback` | Redirect to `/portal/settings?section=ai&oauth=error&error_code=OAUTH_STATE_INVALID` (or 403 on `/start`); user restarts OAuth |
| `PORTAL_AUTH_REQUIRED` | 302 | Missing/expired portal session on `/api/portal/oauth/google/callback` | Redirect `302` to `/portal/login` without consuming `oauth_states` |
| `OAUTH_STATE_EXPIRED` | 410 | `oauth_states` record older than 600s | Redirect to `/portal/settings?section=ai&oauth=error&error_code=OAUTH_STATE_EXPIRED`; user restarts OAuth |
| `OAUTH_ACCESS_DENIED` | 400 | User denied consent on Google OAuth screen | Redirect to `/portal/settings?section=ai&oauth=error&error_code=OAUTH_ACCESS_DENIED` |
| `OAUTH_EXCHANGE_FAILED` | 502 | Google token or userinfo exchange failed (secret-redacted) | Redirect with `error_code=OAUTH_EXCHANGE_FAILED`; retry or inspect server logs |
| `OAUTH_REFRESH_TOKEN_MISSING` | 400 | Google did not return `refresh_token` on initial slot creation | Redirect with `error_code=OAUTH_REFRESH_TOKEN_MISSING`; prompt re-consent |
| `OAUTH_TOKEN_REVOKED` | 401 | `refresh_token` rejected with `invalid_grant` during runtime/probe | Fail closed (no fallback); UI shows `"重新連結 Google 帳號"` for that `slot_id` |
| `PORTAL_INVALID_INPUT` | 400 | Invalid `project_id`, `label`, `base_url`, or `default_model` | Inline validation banner in active pipeline form |
| `PORTAL_CREDENTIAL_NOT_FOUND` | 404 | `slot_id` not found or owned by another `user_id` | Refresh slot list (`loadSlots()`) |

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
|---|---|---|---|---|
| oauth_routes | `oauth=ok` | ok | OAuth link/refresh succeeded and slot saved | `baoserver/portal/oauth_routes.py` (`302 ?oauth=ok`) |
| oauth_routes | `oauth=error` | failed | Explicit validation, state, or exchange error | `baoserver/portal/oauth_routes.py` (`?oauth=error&error_code=...`) |
| oauth_routes | `OAUTH_NOT_CONFIGURED` | not-run | Host `[portal.google_oauth]` disabled or unconfigured | `baoserver/portal/oauth_routes.py` (`503 OAUTH_NOT_CONFIGURED`) |
| oauth_routes | `n/a (state/code always required)` | empty | Empty callback without state/code is rejected as failed | `baoserver/portal/oauth_routes.py` |
| oauth_routes | `OAUTH_EXCHANGE_FAILED` | indeterminate | Upstream Google token endpoint timeout without body | `baoserver/portal/oauth_routes.py` |
| credentials_routes | `ok: true` | ok | Slot CRUD or live probe succeeded | `baoserver/portal/credentials_routes.py` (`200` / `201`) |
| credentials_routes | `PortalError` | failed | Invalid input, missing slot, or failed probe | `baoserver/portal/credentials_routes.py` (`400` / `404`) |
| credentials_routes | `n/a (route always executes)` | not-run | Authenticated route always executes | `baoserver/portal/credentials_routes.py` |
| credentials_routes | `slots: []` | empty | User has zero Vault slots configured | `baoserver/portal/credentials_routes.py` (`GET /api/portal/credentials/slots`) |
| credentials_routes | `{"ok": false}` | indeterminate | Upstream Vertex/Google HTTP timeout without response body | `baoserver/portal/runtime_byok.py` (`test_byok_credential`) |
