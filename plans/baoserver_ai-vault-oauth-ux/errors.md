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
| `OAUTH_PROJECT_REQUIRED` | 409 | A `vertex_oauth` slot has an empty `gcp_project` and an LLM, TTS or probe run was attempted (DD-7). No default project, no Sherpa fallback | UI shows `待選專案` on the slot card; user picks a project (`POST .../slots/{slot_id}/project`) |
| `OAUTH_PROJECT_NOT_ACCESSIBLE` | 400 | Chosen `project_id` is not in the caller's freshly listed ACTIVE projects (DD-8); slot unchanged | Reload the list and choose again |
| `OAUTH_PROJECT_API_DISABLED` | 503 | Google answered `403 SERVICE_DISABLED` for Cloud Resource Manager on the OAuth client's project (DD-6) | Operator enables `cloudresourcemanager.googleapis.com` on `Project-Raw` (task `M3-3`); UI shows `重試` |
| `OAUTH_PROJECT_LIST_FAILED` | 502 | Project listing returned another non-200 or timed out (redacted) | UI shows `重試` calling `GET .../slots/{slot_id}/projects` |
| `PORTAL_INVALID_INPUT` | 400 | Invalid `project_id` (format only, `_PROJECT_ID_RX`), `label`, `base_url`, or `default_model`. An empty project on `/start` is no longer an error (DD-10) | Inline validation banner in active pipeline form |
| `PORTAL_CREDENTIAL_NOT_FOUND` | 404 | `slot_id` not found or owned by another `user_id` | Refresh slot list (`loadSlots()`) |

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
|---|---|---|---|---|
| oauth_routes | `oauth=ok` | ok | OAuth link/refresh succeeded and slot saved | `baoserver/portal/oauth_routes.py` (`302 ?oauth=ok`) |
| oauth_routes | `oauth=error` | failed | Explicit validation, state, or exchange error | `baoserver/portal/oauth_routes.py` (`?oauth=error&error_code=...`) |
| oauth_routes | `OAUTH_NOT_CONFIGURED` | not-run | Host `[portal.google_oauth]` disabled or unconfigured | `baoserver/portal/oauth_routes.py` (`503 OAUTH_NOT_CONFIGURED`) |
| oauth_routes | `project=auto` / `project=pick` | ok | Callback saved the slot; `auto` = exactly one project filled, `pick` = several, user chooses | `baoserver/portal/oauth_routes.py` (`302 ?oauth=ok&project=...`) |
| oauth_routes | `project=none` | empty | Callback saved the slot with an empty project because the Google account has zero ACTIVE projects | `baoserver/portal/oauth_routes.py` (`302 ?oauth=ok&project=none`) |
| oauth_routes | `project=error` | failed | Callback saved the slot with an empty project because project listing failed | `baoserver/portal/oauth_routes.py` (`302 ?oauth=ok&project=error`) |
| oauth_projects | `projects: [...]` | ok | At least one ACTIVE project listed with the user's own token | `baoserver/portal/oauth_projects.py` (`200 {count: n}`) |
| oauth_projects | `OAUTH_PROJECT_API_DISABLED` | failed | Cloud Resource Manager disabled on the OAuth client project, or token revoked | `baoserver/portal/oauth_projects.py` (`503` / `401`) |
| oauth_projects | `n/a (listing runs only for an owned vertex_oauth slot)` | not-run | Listing is skipped on re-auth when the slot already has a project (DD-9) | `baoserver/portal/oauth_routes.py` |
| oauth_projects | `projects: []` | empty | Google account has zero ACTIVE projects; not an error (`200 {count: 0}`) | `baoserver/portal/oauth_projects.py` |
| oauth_projects | `OAUTH_PROJECT_LIST_FAILED` | indeterminate | Listing timed out without a body | `baoserver/portal/oauth_projects.py` |
| oauth_routes | `n/a (state/code always required)` | empty | Empty callback without state/code is rejected as failed | `baoserver/portal/oauth_routes.py` |
| oauth_routes | `OAUTH_EXCHANGE_FAILED` | indeterminate | Upstream Google token endpoint timeout without body | `baoserver/portal/oauth_routes.py` |
| credentials_routes | `ok: true` | ok | Slot CRUD or live probe succeeded | `baoserver/portal/credentials_routes.py` (`200` / `201`) |
| credentials_routes | `PortalError` | failed | Invalid input, missing slot, or failed probe | `baoserver/portal/credentials_routes.py` (`400` / `404`) |
| credentials_routes | `n/a (route always executes)` | not-run | Authenticated route always executes | `baoserver/portal/credentials_routes.py` |
| credentials_routes | `slots: []` | empty | User has zero Vault slots configured | `baoserver/portal/credentials_routes.py` (`GET /api/portal/credentials/slots`) |
| credentials_routes | `{"ok": false}` | indeterminate | Upstream Vertex/Google HTTP timeout without response body | `baoserver/portal/runtime_byok.py` (`test_byok_credential`) |
