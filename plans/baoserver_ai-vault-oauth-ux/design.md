# Design: AI Vault <=3-Field Separated UI & Vertex AI Google OAuth

## Context

This design derives 1:1 from [idef0.json](idef0.json) (`A0`, rendered at [idef0.A0.svg](idef0.A0.svg)) and [grafcet.json](grafcet.json) (`G0` / `S1`, rendered at [grafcet.svg](grafcet.svg) and [grafcet.S1.svg](grafcet.S1.svg)), addressing [BR_20261212_visual_feedback](../../issues/BR_20261212_visual_feedback.md):
- **A1 — 渲染分離式管道表單**: `baoserver/portal/settings_page.py`, `baoserver/portal/static/credentials.js`, `baoserver/portal/static/settings_ctrl.js`, `baoserver/portal/static/style_base.css`
- **A2 — 執行 Google OAuth 授權流程**: `baoserver/portal/oauth_routes.py`, `baoserver/portal/oauth_google.py`, `baoserver/portal/migrations.py`, `baoserver/core/config_schema.py`, `baoserver/core/config_loader.py`, `baoserver/core/config_secrets.py`
- **A3 — 自動更新與解析執行憑證**: `baoserver/portal/runtime.py`, `baoserver/portal/settings.py`, `baoserver/portal/quota.py`, `baoserver/agent/llm_slot_dispatch.py`, `baoserver/agent/llm_direct.py`, `baoserver/portal/runtime_tts.py`, `baoserver/providers/tts/vertex_gemini.py`, `baoserver/edge/h2tts.py`
- **A4 — 管理槽位 CRUD 與連線測試**: `baoserver/portal/vault_types.py`, `baoserver/portal/crypto.py`, `baoserver/portal/credentials_routes.py`, `baoserver/portal/runtime_byok.py`

### Existing Codebase Seams & Contradictions Resolved
1. **Credential Vault Location**: Vault logic lives in `baoserver/portal/crypto.py` (`CredentialVault`) and `baoserver/portal/vault_types.py` (`ALLOWED_PROVIDER_KINDS`, `build_validated_slot_parts`, `MaskedCredential`, `DecryptedCredential`) — there is no `baoserver/portal/credentials.py`.
2. **Existing `update_slot()` Blank-Secret Preservation & `vertex_oauth` Gap**: `baoserver/portal/crypto.py:371-398` `update_slot()` rebuilds payloads via `build_validated_slot_parts()` (`vault_types.py:196-299`), which currently has no `vertex_oauth` branch and falls through to `_validate_api_key(api_key)` (which would reject or wipe OAuth fields). `build_validated_slot_parts` and `update_slot()` MUST add an explicit `vertex_oauth` branch carrying forward encrypted `refresh_token`, `access_token`, `access_token_expires_at`, `token_uri`, `scopes`, `google_email`, `google_sub` while allowing `label`, `default_model`, `gcp_project`, and `gcp_location` updates.
3. **SQLite v7 `user_credentials` CHECK Constraint (`migrations.py:37`) & FK Pragma Boundary (`db.py:157,178-211`)**: `user_credentials` currently enforces `CHECK(provider_kind IN ('cmsgw_relay','gcp_vertex','gemini_ai_studio','openai','openai_compat'))`, which rejects `'vertex_oauth'`. Because SQLite cannot `ALTER` a `CHECK` constraint in place, v14 MUST rebuild `user_credentials` safely while preserving `device_settings.llm_slot_id` / `tts_slot_id` FKs (`migrations.py:110-111`), keeping `_V7_CREDENTIAL_KINDS` (`migrations.py:23`) frozen for historical v7 migration and adding `_V14_CREDENTIAL_KINDS`. Crucially, `PortalDatabase._open_conn()` (`db.py:157`) sets `PRAGMA foreign_keys = ON` and `run_migrations()` (`migrations.py:469`) wraps steps in `with db.transaction():` (`BEGIN IMMEDIATE`). Because SQLite silently ignores `PRAGMA foreign_keys = OFF` inside an active transaction, `run_migrations()` MUST toggle `PRAGMA foreign_keys = OFF` / `ON` via `db.execute(...)` (`db.py:213-220`) strictly **outside** `with db.transaction():`.
4. **Existing Schema-Version=13 & Settings Slot Locks**:
   - All 10 test files asserting `run_migrations(...) == 13` / `[1..13]` must be updated to `14` / `[1..14]`:
     - `baoserver/tests/test_alarm_modes.py:69,71`
     - `baoserver/tests/test_v7_migration.py:71,72,74,129`
     - `baoserver/tests/test_v11_agents_onboarding.py:42,73,74`
     - `baoserver/tests/test_portal_ytlite_control.py:222,223`
     - `baoserver/tests/test_portal_inplace_transfer.py:166,167`
     - `baoserver/tests/test_portal_phase1.py:162`
     - `baoserver/tests/test_v6_users_media_prefs.py:67,68`
     - `baoserver/tests/test_alarm_ringtone_and_silent_yt.py:94,95`
     - `baoserver/tests/test_portal_phase2.py:130,131`
     - `baoserver/tests/test_portal_voices_byok_ux.py:212`
   - `baoserver/portal/settings.py:110` defines `_TTS_SLOT_KINDS = frozenset({"cmsgw_relay", "gcp_vertex", "gemini_ai_studio"})` (checked at `:462` in `_assert_owned_slot`), and `credentials.js:164` defines `ttsCapable` — both must include `"vertex_oauth"`.
5. **`_decrypt_row_payload()` JSON Detection (`crypto.py:221-228`)**: `_decrypt_row_payload` only treats decrypted text as JSON if `"_v7"`, `"ed25519_private_key_pem"`, `"sa_json"`, `"api_key"`, or `"bearer_token"` is present. `vertex_oauth` payloads MUST include `"_v7": 1` (and check `"refresh_token" in parsed`).
6. **Existing UI Test Locks**: `baoserver/tests/test_v7_box_ui_api.py:415, 618-643, 798-806` (`#vault-advanced-details`), `baoserver/tests/test_v11_agents_onboarding.py:404` (`#legacy-manual-api-details`), and `baoserver/tests/test_portal_voices_byok_ux.py:319` (`#byok_curl_input`) are preserved by keeping those IDs inside `"進階／自架中繼"` and updating `test_v7_box_ui_api.py` JS harness.

## Goals / Non-Goals

- **Goals**:
  1. Separate primary AI pipelines (`Vertex AI (Google 授權)`, `Gemini API Key`, `OpenAI / 相容`) into dedicated tabs with **<= 3 visible fields** each and zero cross-pipeline mixing.
  2. Isolate `cmsgw_relay` and `gcp_vertex` SA JSON inside `"進階／自架中繼"` with cURL/JSON paste-config import.
  3. Add in-place `編輯` UI for every existing Vault slot (including `Host cmsgw Slot`) wired to `PATCH /api/portal/credentials/slots/{slot_id}`, preserving blank secrets.
  4. Implement Standard Web OAuth 2.0 (`vertex_oauth`) with PKCE (`S256`), DB-backed single-use `state` bound to `user_id`, AES-256-GCM encrypted `refresh_token`, thread-safe auto-refresh, single 401 retry, and `invalid_grant` re-auth UX.
- **Non-Goals**:
  - No product code edits, commits, pushes, CT 510 mutations, or real speaker audio triggers during plan authoring.
  - No relaxation of multi-tenant `user_id` isolation.

## Decisions

### DD-1: Literal Data & Vault Schema Contracts
- **`provider_kind` enum (`baoserver/portal/vault_types.py`)**:
  `("vertex_oauth", "gemini_ai_studio", "openai", "openai_compat", "cmsgw_relay", "gcp_vertex")`.
- **`user_credentials` encrypted JSON payload (`vertex_oauth`, AAD `f"vertex_oauth:{slot_id}"`)**:
  `{"_v7": 1, "gcp_project": str, "gcp_location": str, "refresh_token": str, "access_token": str, "access_token_expires_at": int, "token_uri": "https://oauth2.googleapis.com/token", "scopes": list[str], "google_email": str, "google_sub": str}`.
  `MaskedCredential` adds `google_email: str = ""` (never exposes tokens). `DecryptedCredential` adds `refresh_token`, `access_token`, `access_token_expires_at`, `token_uri`, `google_email`, `google_sub`.
- **`user_credentials` v14 table rebuild & `oauth_states` table (SQLite migration v14 in `baoserver/portal/migrations.py`)**:
  - Keep `_V7_CREDENTIAL_KINDS` (`migrations.py:23`) frozen for historical v7 replay; define `_V14_CREDENTIAL_KINDS = _V7_CREDENTIAL_KINDS | {"vertex_oauth"}`.
  - Rebuild `user_credentials` safely at the `run_migrations()` (`migrations.py:451-484`) / `PortalDatabase` (`db.py:157,178-220`) boundary:
    1. Run `v1..v13` inside `with db.transaction():` as today and commit.
    2. If `cur_ver < 14`, **strictly outside `with db.transaction():`** on the same `db._conn()` via `db.execute(...)` (`db.py:213-220`), execute `PRAGMA foreign_keys = OFF` and `PRAGMA legacy_alter_table = ON`.
    3. Inside `try:`: enter `with db.transaction():` (`BEGIN IMMEDIATE` at `db.py:188`), run `apply_v14_migration(db)` (create `user_credentials_new` with `CHECK(provider_kind IN ('cmsgw_relay','gcp_vertex','gemini_ai_studio','openai','openai_compat','vertex_oauth'))`, `INSERT INTO user_credentials_new SELECT ... FROM user_credentials`, `DROP TABLE user_credentials`, `ALTER TABLE user_credentials_new RENAME TO user_credentials`, recreate `idx_user_creds_user`, create `oauth_states` + `idx_oauth_states_user_exp`, run `PRAGMA foreign_key_check` asserting 0 violations so `device_settings.llm_slot_id` / `tts_slot_id` at `migrations.py:110-111` remain intact), `INSERT INTO schema_migrations (version, applied_at) VALUES (14, now_fn())`, and exit `with db.transaction():` (`COMMIT`).
    4. In `finally:` (**strictly outside `with db.transaction():`**), execute `db.execute("PRAGMA legacy_alter_table = OFF")` and `db.execute("PRAGMA foreign_keys = ON")`.
  - Create `oauth_states` table: `state TEXT PRIMARY KEY`, `user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE`, `provider_kind TEXT NOT NULL DEFAULT 'vertex_oauth'`, `slot_id TEXT NOT NULL DEFAULT ''`, `pkce_verifier TEXT NOT NULL`, `project_id TEXT NOT NULL`, `gcp_location TEXT NOT NULL DEFAULT 'us-central1'`, `label TEXT NOT NULL DEFAULT ''`, `return_to TEXT NOT NULL DEFAULT '/portal/settings?section=ai'`, `created_at TEXT NOT NULL`, `expires_at TEXT NOT NULL`, `used_at TEXT NULL`; index `idx_oauth_states_user_exp(user_id, expires_at)`. TTL = 600s; atomic single-use `UPDATE ... WHERE state = ? AND used_at IS NULL`.
- **Host Config `[portal.google_oauth]` (`config_schema.py`, `config_loader.py`, `config_secrets.py`)**:
  `GoogleOAuthConfig(enabled=False, client_id="", client_secret_file="", redirect_uri="", scopes=["https://www.googleapis.com/auth/cloud-platform", "openid", "email"])`. `portal.google_oauth.client_secret_file` is registered in `_SECRET_FILE_KEYS` and checked with `check_secret_file(..., required=cfg.portal.google_oauth.enabled)`.

### DD-2: Literal API & Error-Code Contracts
- **`GET /api/portal/oauth/google/status`**: Authenticated (`require_session`). Returns `{ok: true, configured: bool, redirect_uri: str, reason: str}`.
- **`POST /api/portal/oauth/google/start`**: Authenticated + `verify_csrf`. Validates `project_id`, optional `gcp_location`, `label`, `slot_id`. Fails closed with `OAUTH_NOT_CONFIGURED` (503) if unconfigured. Persists PKCE S256 + `state` in `oauth_states` and returns `{ok: true, authorize_url: str}` with `access_type=offline&prompt=consent`.
- **`GET /api/portal/oauth/google/callback`**: Dispatched BEFORE `require_session` in `web_app.py` using the existing `try: ctx = require_session(self.runtime.sessions, hdrs) except PortalAuthError: return _redirect("/portal/login")` pattern from `web_app.py:211-214` (CSRF enforced via single-use `state` bound to `ctx.user_id`). If no valid session exists, redirects `302` to `/portal/login` without consuming `oauth_states`. Otherwise validates `state` + `user_id` + expiry; if `state.slot_id` is non-empty, verifies the target `slot_id` exists in `user_credentials` and belongs to `ctx.user_id` (`provider_kind == "vertex_oauth"`), failing closed with `OAUTH_STATE_INVALID` (403) on mismatch. Exchanges `code` + `pkce_verifier`, fetches `userinfo` (`email`, `sub`), requires `refresh_token` on new slot, upserts `vertex_oauth` slot, and redirects `302` to `/portal/settings?section=ai&oauth=ok&slot_id=<id>` (or `?section=ai&oauth=error&error_code=<CODE>`).
- **In-Place Edit (`PATCH/PUT /api/portal/credentials/slots/{slot_id}`)**: Wired to `CredentialVault.update_slot()` -> `build_validated_slot_parts()`. Blank secret fields preserve existing encrypted secrets. For `vertex_oauth`, `build_validated_slot_parts` and `update_slot()` accept optional OAuth fields and carry forward `refresh_token`, `access_token`, `access_token_expires_at`, `token_uri`, `scopes`, `google_email`, `google_sub` from `prev` while allowing `label`, `default_model`, `gcp_project`, `gcp_location` updates.
- **Error Codes**: `OAUTH_NOT_CONFIGURED` (503), `OAUTH_STATE_INVALID` (400/403), `OAUTH_STATE_EXPIRED` (410), `OAUTH_ACCESS_DENIED` (400), `OAUTH_EXCHANGE_FAILED` (502), `OAUTH_REFRESH_TOKEN_MISSING` (400), `OAUTH_TOKEN_REVOKED` (401).

### DD-3: Runtime LLM + TTS Execution & Cache Isolation
- **`refresh_vertex_oauth_token()` (`baoserver/portal/oauth_google.py`)**: Per-`slot_id` `threading.Lock`; returns cached `access_token` if `now < expires_at - 60`; otherwise refreshes via `refresh_token`, persists rotated tokens via `vault.update_oauth_tokens()`, and raises `OAUTH_TOKEN_REVOKED` on `invalid_grant` (zero silent fallback).
- **Quota Targets (`baoserver/portal/quota.py:19-68`)**: Add `refresh_token: str = ""`, `access_token: str = ""`, `access_token_expires_at: int = 0`, `token_uri: str = "https://oauth2.googleapis.com/token"`, and `oauth_cred_hash: str = ""` (with `__repr__` keeping `secrets='<REDACTED>'`) to both `LlmExecutionTarget` and `TtsExecutionTarget`.
- **LLM (`llm_slot_dispatch.py`, `llm_direct.py`, `quota.py`)**: `slot_vertex_oauth` dispatches to `dispatch_slot_vertex_oauth` (`Authorization: Bearer <tok>` against `build_vertex_generate_content_url`), performing at most one forced refresh + retry on HTTP 401.
- **TTS & Cache (`runtime_tts.py`, `vertex_gemini.py`, `h2tts.py`)**:
  - `VertexGeminiTtsProvider` adds `transport="vertex_oauth"` with single 401 retry.
  - `baoserver/edge/h2tts.py` (currently 753 LOC; keep edits <= 15 net lines so file stays <= 800 LOC, or move helper to `runtime_tts.py`) updates all four sites:
    1. `:279` (`_is_tts_cache_allowed`): add `"slot_vertex_oauth"` to cloud TTS modes.
    2. `:297` (`_build_tts_cache_key`): include `getattr(target, 'oauth_cred_hash', '')` (or hashed `refresh_token`) in `cred_raw` so cache survives token refresh with zero cross-tenant leakage.
    3. `:360` (`_synthesize_one`): add `"slot_vertex_oauth"` to `tts_mode in ("slot_cmsgw_relay", "slot_gcp_vertex", "slot_vertex_oauth")`.
    4. `:457` (`_prepare_tts_params`): add `"slot_vertex_oauth"` to `tts_target.mode in ("slot_cmsgw_relay", "slot_gcp_vertex", "slot_vertex_oauth")`.
- **Live Probe (`runtime_byok.py`)**: `POST /api/portal/credentials/test` for `vertex_oauth` refreshes token and probes Vertex AI endpoint with full secret redaction.

### DD-4: Minimalist Separated Portal UI (`frontend-design` Compliant)
- **4 Pipeline Tabs** (`0px` height jump, `>= 44px` touch targets):
  1. `Vertex AI (Google 授權)` (`vertex_oauth`): `GCP Project ID` + `連線名稱（選填）` + `"連結 Google 帳號"` (2 inputs).
  2. `Gemini API Key` (`gemini_ai_studio`): `API 金鑰` + `連線名稱（選填）` (2 inputs).
  3. `OpenAI / 相容` (`openai` / `openai_compat`): `API 金鑰` + `自訂網址 Base URL（選填，OpenAI 可留空）` + `連線名稱（選填）` (3 inputs).
  4. `進階／自架中繼`: Collapsed `#vault-advanced-details` containing `#byok_curl_input` + `cmsgw_relay` / `gcp_vertex` SA JSON.
- **In-Place Slot Edit (`#byok-list`)**: Every slot card renders `測試`, `編輯`, `刪除` (`>= 44px`). Clicking `編輯` opens an inline edit form pre-filling metadata with blank secret inputs (`"留空則保留現有加密金鑰"`) and submits `PATCH /api/portal/credentials/slots/{slot_id}`.
- **CSP & Mobile**: Zero inline `style=` / `innerHTML`; `createElementNS` for SVGs; `overflowX === 0` at `390x844` and `1280x800`.

### DD-5: Operator Setup Checklist (GCP OAuth Client on CT 510)
1. GCP Console -> Credentials -> Create OAuth 2.0 Client ID (**Web application**), Authorized redirect URI = `https://baoserver.example.com/api/portal/oauth/google/callback`.
2. Enable `aiplatform.googleapis.com` in target GCP project.
3. On CT 510: store client secret in `/etc/baoserver/google-oauth-client-secret` (`chmod 0640`), add `[portal.google_oauth]` to `/etc/baoserver/baoserver.toml`, restart `baoserver`, verify `GET /api/portal/oauth/google/status` returns `configured: true`.

## Risks / Trade-offs

- **OAuth Session Cookie on Redirect**: If user's portal session expires while consenting on Google, `/api/portal/oauth/google/callback` catches `PortalAuthError` from `require_session(self.runtime.sessions, hdrs)` (`web_app.py:211-214`) and redirects `302` to `/portal/login` without consuming `oauth_states`.
- **Google `refresh_token` Omission on Re-Consent**: Mitigated by forcing `access_type=offline&prompt=consent` and rejecting missing `refresh_token` on new slots with `OAUTH_REFRESH_TOKEN_MISSING`.
- **Existing Test Locks & `h2tts.py` LOC Ceiling**: Preserved via compatibility IDs (`#legacy-manual-api-details`, `#vault-advanced-details`, `#byok_curl_input`), targeted updates to `test_v7_box_ui_api.py`, `test_alarm_modes.py` (v14), and `test_v7_migration.py` (v14), and bounding `h2tts.py` edits to stay <= 800 LOC.

## Critical Files

- `baoserver/core/config_schema.py`, `baoserver/core/config_loader.py`, `baoserver/core/config_secrets.py`
- `baoserver/portal/migrations.py`, `baoserver/portal/vault_types.py`, `baoserver/portal/crypto.py`, `baoserver/portal/settings.py`
- `baoserver/portal/oauth_google.py`, `baoserver/portal/oauth_routes.py`, `baoserver/portal/web_app.py`
- `baoserver/portal/quota.py`, `baoserver/portal/runtime_byok.py`, `baoserver/portal/runtime_tts.py`
- `baoserver/agent/llm_slot_dispatch.py`, `baoserver/agent/llm_direct.py`, `baoserver/providers/tts/vertex_gemini.py`, `baoserver/edge/h2tts.py`
- `baoserver/portal/settings_page.py`, `baoserver/portal/static/credentials.js`, `baoserver/portal/static/settings_ctrl.js`, `baoserver/portal/static/style_base.css`
