# Specification: AI Vault <=3-Field Separated UI & Vertex AI Google OAuth

## Purpose

Simplify `/portal/settings?section=ai` by replacing the 9-field `#vault-extra-fields` form wall with strictly separated per-pipeline tabs (`<= 3` visible fields per primary pipeline), isolating `cmsgw_relay` and `gcp_vertex` SA JSON in `"進階／自架中繼"`, adding in-place `編輯` support for all Vault slots, and introducing first-class Vertex AI Google OAuth (`vertex_oauth`).

## Requirements

### Requirement: Vertex AI Google OAuth 2.0 Flow (`vertex_oauth`)
- **REQ-OAUTH-01**: Host configuration `[portal.google_oauth]` provides `enabled`, `client_id`, `client_secret_file`, `redirect_uri`, and `scopes`. When unconfigured or disabled, OAuth start/callback fail closed with `OAUTH_NOT_CONFIGURED` (HTTP 503).
- **REQ-OAUTH-02**: `GET /api/portal/oauth/google/status` returns `{ok: true, configured: bool, redirect_uri: str}` without leaking `client_secret`.
- **REQ-OAUTH-03**: `POST /api/portal/oauth/google/start` requires an authenticated session + CSRF token, (~~validates `project_id`~~ superseded by REQ-OAUTH-05: no project is required before consent) and, if `slot_id` is non-empty, verifies ownership by `ctx.user_id` and `provider_kind == "vertex_oauth"`, failing closed with `OAUTH_STATE_INVALID` 403 on mismatch), generates a 48-byte URL-safe `state` and PKCE `S256` `code_verifier`/`code_challenge`, persists a 600s single-use record in `oauth_states` bound to `ctx.user_id`, and returns `{ok: true, authorize_url: str}` with `access_type=offline&prompt=consent`.
- **REQ-OAUTH-04**: `GET /api/portal/oauth/google/callback` checks the session using the `try: ctx = require_session(self.runtime.sessions, hdrs) except PortalAuthError: return _redirect("/portal/login")` pattern (`web_app.py:211-214`) without consuming `oauth_states` when unauthenticated. Otherwise it atomically consumes `state` (verifying `ctx.user_id == state_row.user_id`, expiry, and `slot_id` ownership if non-empty), exchanges `code` + `code_verifier` at Google's token endpoint, fetches `userinfo` (`email`, `sub`), requires `refresh_token` for new slots, encrypts the `vertex_oauth` JSON payload via `ByokCrypto`, upserts `user_credentials`, and redirects to `/portal/settings?section=ai&oauth=ok&slot_id=<id>`.

#### Scenario: User links Vertex AI via Google OAuth
1. ~~User enters `GCP Project ID`~~ (superseded, REQ-OAUTH-05) User optionally enters `連線名稱` in the `Vertex AI (Google 授權)` tab and clicks `"連結 Google 帳號"`.
2. Browser calls `POST /api/portal/oauth/google/start` and redirects to Google consent screen.
3. Google redirects back to `/api/portal/oauth/google/callback?code=...&state=...`; server exchanges the code, stores the encrypted `vertex_oauth` slot, and redirects to `/portal/settings?section=ai&oauth=ok&slot_id=...`.

- **REQ-OAUTH-05** (amendment 2026-12-12, user ruling 「改成授權後再選專案」): `/start` needs no `project_id`. After the token exchange the server lists the caller's ACTIVE GCP projects with the user's own access token (Cloud Resource Manager v3 `projects:search`, DD-6). Exactly one project: the slot is created with it (`project=auto`). More than one: the slot is created with `gcp_project=""` and the user picks from a `<select>` (`project=pick`). None: the slot is created with `gcp_project=""` and a clear message is shown (`project=none`). List failure: slot kept with `gcp_project=""` and a retry control (`project=error`).
- **REQ-OAUTH-06**: Re-auth (`slot_id` non-empty) keeps an existing non-empty project and skips the list call (DD-9).
- **REQ-OAUTH-07**: `GET /api/portal/oauth/google/slots/{slot_id}/projects` and `POST /api/portal/oauth/google/slots/{slot_id}/project` require session ownership of the slot; the POST also requires CSRF, `_PROJECT_ID_RX`, and membership of the chosen project in the freshly listed set (`OAUTH_PROJECT_NOT_ACCESSIBLE` otherwise). No response carries a token (DD-8).
- **REQ-EXEC-04**: Every LLM, TTS and probe execution on a `vertex_oauth` slot with an empty `gcp_project` fails closed with `OAUTH_PROJECT_REQUIRED` (409). There is no default project and no fallback to Sherpa (DD-7).

#### Scenario: Link with one accessible project
1. User clicks `連結 Google 帳號` without typing any project.
2. Callback exchanges the code, lists ACTIVE projects (1 row), stores the slot with that project and redirects with `project=auto`; banner shows the selected project id.

#### Scenario: Link with several projects
1. Callback finds 3 projects, stores the slot with `gcp_project=""`, redirects with `project=pick`.
2. The slot card shows `待選專案` and a `<select>`; choosing one calls `POST .../project`; the slot card then shows the project.

#### Scenario: Link with no project
1. Callback finds 0 projects, stores the slot with an empty project, redirects with `project=none`; the banner states the Google account has no usable GCP project. A voice turn on that slot fails with `OAUTH_PROJECT_REQUIRED`.

### Requirement: Runtime LLM + TTS Execution & Cache Isolation for `vertex_oauth`
- **REQ-EXEC-01**: `PortalRuntime.resolve_llm_execution`, `QuotaManager`, `llm_slot_dispatch.py`, `runtime_tts.py`, and `vertex_gemini.py` support `provider_kind = "vertex_oauth"` (`mode = "slot_vertex_oauth"`).
- **REQ-EXEC-02**: Access tokens are refreshed under a per-slot `threading.Lock` when expired (60s skew). On HTTP 401 from Vertex AI, the executor performs at most one forced refresh + retry; `invalid_grant` raises `OAUTH_TOKEN_REVOKED` with zero silent fallback.
- **REQ-EXEC-03**: `baoserver/edge/h2tts.py` `_is_tts_cache_allowed` (`:279`), `_build_tts_cache_key` (`:297`), `_synthesize_one` (`:360`), and `_prepare_tts_params` (`:457`) support `slot_vertex_oauth` and isolate cache entries by `(mode, owner_user_id, provider_id, slot_id, gcp_project, gcp_location, cred_hash)`. `baoserver/portal/settings.py` `_TTS_SLOT_KINDS` includes `"vertex_oauth"`.

#### Scenario: Expired access token auto-refreshes during voice turn
1. Device triggers a voice turn bound to a `vertex_oauth` slot whose `access_token` is expired.
2. `refresh_vertex_oauth_token` acquires the per-slot lock, refreshes via `refresh_token`, persists the new encrypted `access_token`, and completes the Vertex AI request.

### Requirement: Separated <=3-Field Vault UI & In-Place Slot Edit
- **REQ-UI-01**: Primary pipelines each expose **<= 3 visible fields** with zero cross-pipeline field leakage: `Vertex AI (Google 授權)` (1 input, amended 2026-12-12 from 2), `Gemini API Key` (2 inputs), `OpenAI / 相容` (3 inputs).
- **REQ-UI-02**: `cmsgw_relay` and `gcp_vertex` (SA JSON) live exclusively inside `"進階／自架中繼"`.
- **REQ-UI-03**: Every existing slot card in `#byok-list` (including `Host cmsgw Slot`) renders an `編輯` button calling `PATCH /api/portal/credentials/slots/{slot_id}`, preserving existing encrypted secrets when secret fields are left blank.

#### Scenario: In-place edit preserves encrypted secret
1. User clicks `編輯` on `Host cmsgw Slot`, updates `label`, leaves `Ed25519 私鑰 PEM` blank, and submits.
2. Browser sends `PATCH /api/portal/credentials/slots/{slot_id}` without secret fields; `update_slot()` preserves the existing ciphertext and returns the updated `MaskedCredential`.

## Acceptance Checks

1. Unit tests pass for PKCE/state single-use & cross-user rejection, `invalid_grant` -> `OAUTH_TOKEN_REVOKED`, single 401 retry, TTS cache key isolation, and `PATCH` blank-secret preservation.
2. Playwright/CDP QA confirms `<= 3` visible inputs per primary pipeline, `0px` tab height jump, `>= 44px` touch targets, `overflowX === 0` at `390x844` and `1280x800`, and zero inline `style=` / `innerHTML`.
