# Errors: baoserver/unified-membership

## Outcome Codomain

Every functional module (`A1..A5`) declares the complete outcome codomain it can emit (`ok`, `failed`, `not-run`, `empty`, `indeterminate`) and its emission site.

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| A1 Enforce Trusted Proxy & Public Ingress | `origin_resolved` | ok | Verified client IP, TLS status (`is_https`), and canonical origin passed to router/cookies | `baoserver/portal/proxy.py:resolve_client_origin` |
| A1 Enforce Trusted Proxy & Public Ingress | `rate_limit_or_origin_rejected` | failed | Auth/OAuth sliding-window rate limit exceeded (`429`) or invalid `?next=` open-redirect sanitized | `baoserver/portal/web_app.py:PortalRouter` |
| A1 Enforce Trusted Proxy & Public Ingress | `untrusted_proxy_headers_ignored` | not-run | Request arrived from non-trusted TCP peer; `X-Forwarded-*` parsing bypassed cleanly | `baoserver/portal/proxy.py:resolve_client_origin` |
| A1 Enforce Trusted Proxy & Public Ingress | `empty_proxy_list` | empty | `trusted_proxy_ips=[]` configured; pure direct peer behavior with zero trusted hops | `baoserver/portal/proxy.py:is_trusted_proxy` |
| A1 Enforce Trusted Proxy & Public Ingress | n/a (per-request header parse) | indeterminate | Client origin resolves deterministically per HTTP request | n/a (pure header evaluation) |
| A2 Manage Unified Schema, Users & Entitlements | `user_entitlement_updated` | ok | SQLite v6 migrated, `/portal/users` rendered, or `ytlite_entitled` / status committed | `baoserver/portal/users_routes.py` & `auth.py` |
| A2 Manage Unified Schema, Users & Entitlements | `owner_guard_or_last_owner_denied` | failed | Non-owner (`403 PORTAL_OWNER_REQUIRED`), CSRF (`403`), or last-owner lock (`409 PORTAL_LAST_OWNER_PROTECTED`) | `baoserver/portal/users_routes.py` |
| A2 Manage Unified Schema, Users & Entitlements | `v6_migration_already_applied` | not-run | Boot verified `schema_migrations` already includes version `6`; DDL skipped idempotently | `baoserver/portal/db.py:_apply_v6_migration` |
| A2 Manage Unified Schema, Users & Entitlements | `no_member_users_yet` | empty | User list holds only initial `owner` account (`members=[]`) | `baoserver/portal/auth.py:AuthService.list_users` |
| A2 Manage Unified Schema, Users & Entitlements | n/a (ACID WAL transaction) | indeterminate | Single SQLite transaction commits entitlement + session revocation synchronously | n/a (ACID SQLite WAL) |
| A3 Sign Ed25519 JWKS & Issue IdP Tokens | `eddsa_token_signed` | ok | JWKS built or Ed25519 JWT / `X-Bao-User-Token` signed using active `kid` | `baoserver/portal/idp_crypto.py:IdpKeyManager` |
| A3 Sign Ed25519 JWKS & Issue IdP Tokens | `idp_key_unsafe_or_invalid_jwt` | failed | PEM key missing/unsafe perms (`500 SECRET_IDP_KEY_UNSAFE`) or bad signature/expired JWT | `baoserver/portal/idp_crypto.py` |
| A3 Sign Ed25519 JWKS & Issue IdP Tokens | `rotation_grace_skipped` | not-run | Zero previous keys in `verify_only` status; only active key advertised in JWKS | `baoserver/portal/idp_crypto.py:build_jwks_payload` |
| A3 Sign Ed25519 JWKS & Issue IdP Tokens | `empty_retired_keys` | empty | All expired grace keys purged (`verify_only=[]`) | `baoserver/portal/idp_crypto.py` |
| A3 Sign Ed25519 JWKS & Issue IdP Tokens | n/a (in-memory Ed25519 sign) | indeterminate | Signing & verification run synchronously in-process (~100us) | n/a (CPU crypto op) |
| A4 Serve OAuth2 Auth Code + PKCE Flow | `oauth_flow_completed` | ok | Auth code issued/consumed atomically with S256 PKCE + ID token & `/oauth/userinfo` served | `baoserver/portal/oauth_routes.py` |
| A4 Serve OAuth2 Auth Code + PKCE Flow | `oauth_validation_or_grant_failed` | failed | Unknown client, exact redirect mismatch, missing PKCE, replayed/expired code (`OAUTH_*`), or unentitled user | `baoserver/portal/oauth_routes.py` |
| A4 Serve OAuth2 Auth Code + PKCE Flow | `unauthenticated_redirect_to_login` | not-run | Browser lacked valid `__Host-bao_sid`; 302 redirected to `/portal/login?next=...` | `baoserver/portal/oauth_routes.py` |
| A4 Serve OAuth2 Auth Code + PKCE Flow | `no_pending_auth_codes` | empty | Expired `oauth_auth_codes` cleanup found `0` stale rows to prune | `baoserver/portal/oauth_routes.py:OAuthProviderStore` |
| A4 Serve OAuth2 Auth Code + PKCE Flow | `auth_code_pending_exchange` (monotone `expires_at`) | indeterminate | Single-use auth code persisted awaiting RP back-channel `POST /oauth/token` up to 60s | `baoserver/portal/oauth_routes.py:OAuthProviderStore.issue_code` |
| A5 Propagate Identity to Voice & `ytlite` | `voice_identity_propagated` | ok | Device owner `ytlite_entitled` verified under `unified_membership`; `X-Bao-User-Token` attached | `baoserver/portal/ytlite_coordinator.py` & `providers/media/ytlite.py` |
| A5 Propagate Identity to Voice & `ytlite` | `unified_entitlement_refused` | failed | Owner `ytlite_entitled=0` or `disabled_at != NULL` denied fail-closed (`0` CT 105 calls) | `baoserver/portal/ytlite_coordinator.py:evaluate_device_policy` |
| A5 Propagate Identity to Voice & `ytlite` | `legacy_policy_mode_active` | not-run | `member_access` is `'owner_only'` or `'all_users'`; per-user `ytlite_entitled` flag ignored for parity | `baoserver/portal/ytlite_coordinator.py` |
| A5 Propagate Identity to Voice & `ytlite` | `no_device_owner_bound` | empty | Unbound non-legacy speaker queried; `owner_user_id=None` resolves cleanly to denied | `baoserver/portal/runtime.py:resolve_device_owner_info` |
| A5 Propagate Identity to Voice & `ytlite` | n/a (turn-local check) | indeterminate | Policy & 60s JWT minting resolve synchronously before CT 105 HTTP request | n/a (per-turn evaluation) |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `PORTAL_OWNER_REQUIRED` | `member` requests `/portal/users`, `/api/portal/admin/users/*` | HTTP `403 Forbidden` | Sign in as `owner`; nav item omitted for `member` |
| `PORTAL_LAST_OWNER_PROTECTED` | Owner attempts to disable self or demote/disable last active `owner` | HTTP `409 Conflict` | Promote/create another active `owner` first |
| `SECRET_IDP_KEY_UNSAFE` | `/etc/baoserver/portal-idp-ed25519.pem` missing, unreadable, or world-writable | HTTP `500 Internal Server Error` | Provision `0640 root:baoserver` Ed25519 PEM key |
| `OAUTH_INVALID_CLIENT` | Unknown/disabled `client_id` or bad `client_secret` on `/oauth/token` | HTTP `401` / `400` JSON `invalid_client` | Verify registered `oauth_clients` row & LAN RP secret |
| `OAUTH_INVALID_REQUEST` | Unregistered `redirect_uri`, missing `code_challenge`, or non-`S256` method | HTTP `400` direct error (never redirect to unverified URI!) | Fix RP OAuth2 authorize URL parameters |
| `OAUTH_INVALID_GRANT` | Expired, unknown, already-consumed (`consumed_at != NULL`), or bad `code_verifier` PKCE | HTTP `400` JSON `invalid_grant` | Restart fresh login from RP `/oauth/authorize` |
| `OAUTH_ACCESS_DENIED` | Authenticated user has `ytlite_entitled = 0` or `disabled_at != NULL` | 302 callback `?error=access_denied` (or localized denial banner) | Owner toggles `ytlite_entitled = 1` in `/portal/users` |
| `PORTAL_RATE_LIMITED` | Too many login or `/oauth/*` attempts keyed by verified `client_ip` | HTTP `429 Too Many Requests` + `Retry-After` | Wait `Retry-After` seconds; verify CT 509 forwards `X-Real-IP` |
| `YTLITE_MEMBER_DENIED` | Voice turn under `unified_membership` where bound owner lacks `ytlite_entitled` or is disabled | Spoken refusal (`抱歉，此音箱目前未開放媒體串流功能...`) | Enable `ytlite_entitled` for owner or bind speaker to entitled account |
