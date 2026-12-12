# Observability: AI Vault <=3-Field Separated UI & Vertex AI Google OAuth

## Events

Structured audit events emitted via `_log_fn` (all secrets strictly redacted):
1. `portal.oauth.start`: `{user_id, provider_kind: "vertex_oauth", slot_id}` (`project_id` removed, DD-10) (never logs `pkce_verifier` or `state`).
2. `portal.oauth.callback.ok`: `{user_id, slot_id, provider_kind: "vertex_oauth", key_masked}` (never logs `code`, `access_token`, or `refresh_token`).
3. `portal.oauth.callback.error`: `{user_id, error_code, detail_redacted}`.
4. `portal.oauth.refresh.ok`: `{user_id, slot_id, expires_at}`.
5. `portal.oauth.refresh.revoked`: `{user_id, slot_id, error_code: "OAUTH_TOKEN_REVOKED"}`.
7. `portal.oauth.projects.listed`: `{user_id, slot_id, count, truncated}` (never logs tokens or project names beyond the count). `portal.oauth.project.selected`: `{user_id, slot_id, project_id}`. `portal.oauth.project.error`: `{user_id, slot_id, error_code}`.
6. `portal.byok.updated`: `{user_id, slot_id, provider_id, key_masked}` on `PATCH/PUT /api/portal/credentials/slots/{slot_id}`.

## Metrics

- `oauth_start_total{outcome}`: Counter for `POST /api/portal/oauth/google/start` (`ok` | `not_configured` | `invalid_input`).
- `oauth_callback_total{outcome}`: Counter for `GET /api/portal/oauth/google/callback` (`ok` | `state_invalid` | `state_expired` | `access_denied` | `exchange_failed` | `refresh_missing`).
- `oauth_refresh_total{outcome}`: Counter for `refresh_vertex_oauth_token` (`cache_hit` | `refreshed` | `revoked`).
- `byok_probe_latency_ms{provider_kind}`: Latency histogram/summary reported by `POST /api/portal/credentials/test`.
