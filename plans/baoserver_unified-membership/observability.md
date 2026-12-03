# Observability: baoserver/unified-membership

## Events

All structured JSONL events sanitize credentials (`redact_secret`) and NEVER record `code`, `code_verifier`, `client_secret`, signed JWT strings, cookies, or raw Ed25519 private keys:

- `portal.proxy.untrusted_forwarded_header`: Emitted (rate-limited/sampled) when non-trusted peer supplies `X-Forwarded-Proto`/`X-Forwarded-For` headers directly (`{remote_ip_masked, ignored: true}`).
- `portal.users.entitlement_updated`: Emitted on `/api/portal/admin/users/{user_id}` mutations (`{actor_user_id, target_user_id, role, ytlite_entitled, host_quota_entitled, disabled}`).
- `portal.oauth.authorize_issued`: Emitted when single-use PKCE auth code is issued (`{client_id, sub, scope, first_party}`).
- `portal.oauth.token_exchanged`: Emitted on `/oauth/token` success or `invalid_grant` replay rejection (`{client_id, sub, outcome, error_code}`).
- `portal.idp.key_loaded`: Emitted at startup/rotation (`{kid, status, key_source}`).
- `ytlite.voice.unified_decision`: Emitted when `member_access == "unified_membership"` evaluates (`{devid, owner_sub, entitled, allowed, token_attached}`).

## Metrics

Thread-safe counters exposed via `PortalRuntime` internal telemetry and Prometheus/JSON diagnostics:

- `portal_proxy_requests_total{trusted_proxy="true|false",scheme="http|https"}`: Ingress counts distinguishing CT 509 proxied HTTPS traffic vs LAN direct requests.
- `portal_oauth_authorize_total{outcome="issued|login_redirect|access_denied|invalid_request"}`: OAuth2 authorization step outcomes.
- `portal_oauth_token_total{outcome="ok|invalid_client|invalid_grant|replay_blocked"}`: Back-channel PKCE exchanges and replay blocks.
- `ytlite_unified_voice_decisions_total{outcome="permitted|denied_unentitled|denied_disabled"}`: Unified voice media turn gating counters.
