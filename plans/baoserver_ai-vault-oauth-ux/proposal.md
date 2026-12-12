# Proposal: AI Vault <=3-Field Separated UI & Vertex AI Google OAuth

- **Slug**: `baoserver/ai-vault-oauth-ux`
- **Trigger BR**: [BR_20261212_visual_feedback](../../issues/BR_20261212_visual_feedback.md)
- **Target Repo**: `/home/user/projects/baobao`

## Why

1. **Form Wall & Cross-Pipeline Mixing (`#vault-extra-fields`)**: On `/portal/settings?section=ai`, `baoserver/portal/settings_page.py` and `baoserver/portal/static/credentials.js` currently render 9 technical fields (`base_url`, `default_model`, `client_id`, `account_mode`, `pinned_account_id`, `auth_mode`, `ed25519_private_key_pem`, `gcp_project`, `gcp_location`) in a single `#vault-extra-fields` block, mixing OpenAI, `cmsgw_relay`, and `gcp_vertex` SA JSON inputs together.
2. **Missing In-Place Edit UI**: Although `PATCH/PUT /api/portal/credentials/slots/{slot_id}` and `CredentialVault.update_slot()` already exist and preserve encrypted secrets when secret fields are left blank (`baoserver/portal/crypto.py:377-398`), `#byok-list` in `credentials.js:215-240` only renders `測試` and `刪除` buttons with no `編輯` control.
3. **No Consumer-Friendly Vertex AI OAuth Pipeline**: Users who want to use Google Cloud Vertex AI must manually export a Service Account JSON (`gcp_vertex`) or configure an enterprise `cmsgw_relay` Ed25519 key. Standard Web OAuth 2.0 (`vertex_oauth`) with a single `"連結 Google 帳號"` button does not exist yet. Amendment 2026-12-12 (user ruling 「改成授權後再選專案」): the GCP project is no longer typed before consent; it is listed and chosen after consent (design DD-6..DD-12).

## What Changes

1. **Separated Per-Pipeline UI (<= 3 Visible Fields)**:
   - Replace the mixed `#vault-extra-fields` form wall with strictly separated pipeline tabs/panels.
   - Primary pipelines (`Vertex AI (Google 授權)`, `Gemini API Key`, `OpenAI / 相容`) each expose **<= 3 visible fields** with zero cross-pipeline field or placeholder leakage.
2. **Dedicated "進階／自架中繼" Section**:
   - Move `cmsgw_relay` and `gcp_vertex` (SA JSON) into a dedicated `"進階／自架中繼"` collapsible section with paste-config/JSON import (preserving `#byok_curl_input` and `#vault-advanced-details` compatibility) and full in-place edit support.
3. **In-Place Edit for All Vault Slots**:
   - Every slot in `#byok-list` (including `Host cmsgw Slot`) gets an `編輯` button wired to `PATCH /api/portal/credentials/slots/{slot_id}` that pre-fills non-secret metadata and leaves secret inputs blank to preserve existing AES-256-GCM ciphertext.
4. **First-Class Vertex AI Google OAuth (`vertex_oauth`)**:
   - Standard Web OAuth 2.0 with callback `https://baoserver.example.com/api/portal/oauth/google/callback`, configured via `/etc/baoserver/baoserver.toml` `[portal.google_oauth]` (fail-closed when unconfigured, zero secrets in git).
   - PKCE (`S256`), DB-backed single-use CSRF `state` bound to `user_id` (`oauth_states` table, v14 migration), `access_type=offline&prompt=consent`, AES-GCM encrypted `refresh_token` in Vault, thread-safe auto-refresh of `access_token`, single retry on HTTP 401, and clean `invalid_grant` re-authorization UX.

## Capabilities

- `vertex_oauth`: Google OAuth 2.0 Web flow with PKCE S256, DB-backed single-use `state`, encrypted `refresh_token` storage, auto-refresh, and Vertex AI LLM + TTS execution.
- `vault_separated_ui`: Per-pipeline separated Vault UI (`<= 3` visible fields per primary pipeline), `"進階／自架中繼"` isolation, and in-place slot editing for all slot types.

## Impact

- **Backend**: `baoserver/core/config_*.py`, `baoserver/portal/migrations.py`, `baoserver/portal/vault_types.py`, `baoserver/portal/crypto.py`, `baoserver/portal/oauth_google.py`, `baoserver/portal/oauth_routes.py`, `baoserver/portal/web_app.py`, `baoserver/portal/quota.py`, `baoserver/agent/llm_slot_dispatch.py`, `baoserver/agent/llm_direct.py`, `baoserver/portal/runtime_tts.py`, `baoserver/providers/tts/vertex_gemini.py`, `baoserver/edge/h2tts.py`, `baoserver/portal/runtime_byok.py`.
- **Frontend**: `baoserver/portal/settings_page.py`, `baoserver/portal/static/credentials.js`, `baoserver/portal/static/settings_ctrl.js`, `baoserver/portal/static/style_base.css`.
- **Tests & Docs**: `baoserver/tests/test_v7_box_ui_api.py` (harness update) + new OAuth/Vault/UI tests + `issues/BR_20261212_visual_feedback.md` closure on deploy.
