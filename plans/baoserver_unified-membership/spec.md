# Spec: baoserver/unified-membership

## Purpose

Define verifiable security, identity, proxy-trust, schema migration, OAuth2/PKCE, voice entitlement, and cross-repo contract requirements for publicly publishing `https://baoserver.example.com/` and unifying membership/SSO with `ytlite` (`idef0.json` `A1..A5`, `grafcet.json` `S0..S3`).

## Requirements

### Requirement: Trusted Proxy & Public Ingress Isolation (`A1`)

`baoserver` SHALL resolve client IP (`client_ip`), TLS scheme (`is_https`), and canonical origin (`public_origin`) by trusting `X-Real-IP`, `X-Forwarded-For` (rightmost untrusted hop), and `X-Forwarded-Proto` **ONLY** when the TCP peer IP is in configured `portal.trusted_proxy_ips`.

#### Scenario: Untrusted Peer Spoofing Forwarded Headers Is Ignored
- **WHEN** a TCP peer outside `portal.trusted_proxy_ips` sends `X-Forwarded-Proto: https` or `X-Forwarded-For: 1.2.3.4` directly to `:8443`
- **THEN** `resolve_client_origin()` ignores all forwarded headers, sets `is_https = is_tls_conn`, keys rate limiters on the true TCP `remote_ip`, and prevents `Secure` / `Host` confusion.

#### Scenario: CT 509 Trusted Proxy Resolves Real Client IP and Hardened Cookies
- **WHEN** CT 509 (`192.168.50.89`, present in `trusted_proxy_ips`) proxies `https://baoserver.example.com/portal/login` with `X-Forwarded-Proto: https`, `X-Real-IP: 203.0.113.10`, and `X-Forwarded-For: 9.9.9.9, 203.0.113.10`
- **THEN** `resolve_client_origin()` resolves `client_ip = "203.0.113.10"` (rejecting spoofed left-side `9.9.9.9`), `is_https = True`, and issues `__Host-bao_sid` + `__Host-bao_pre_csrf` with `Path=/; HttpOnly; SameSite=Lax; Secure` and zero `Domain` attribute (never `Domain=.example.com`).

### Requirement: Schema v6 Migration, Member Governance & D-13 Isolation (`A2`)

SQLite migration `v5 -> v6` SHALL idempotently add `users.ytlite_entitled`, `oauth_clients`, `oauth_auth_codes`, and `idp_signing_keys`, and `/portal/users` + `/api/portal/admin/users/*` SHALL allow `owner` accounts to inspect and govern member entitlements fail-closed.

#### Scenario: Owner-Only Access & Last-Owner Safety Guard
- **WHEN** a `member` requests `/portal/users` or `/api/portal/admin/users/*`, OR an `owner` attempts to disable or demote the sole remaining active `owner`
- **THEN** `member` requests fail closed with HTTP `403 PORTAL_OWNER_REQUIRED` and hidden nav, self/last-owner lockouts fail with HTTP `409 PORTAL_LAST_OWNER_PROTECTED`, and disabling any user atomically revokes their active `sessions` and pending `oauth_auth_codes`.

#### Scenario: Independent BYOK Host Quota Isolation (D-13)
- **WHEN** a `member` holds `ytlite_entitled = 1` and `host_quota_entitled = 0`
- **THEN** `QuotaGuard` continues blocking host `cmsgw` LLM/TTS access (requiring user BYOK credentials), guaranteeing `ytlite_entitled` never leaks paid host AI quota.

### Requirement: Ed25519 JWKS Discovery & Key Rotation (`A3`)

`baoserver` SHALL publish active and verification-grace Ed25519 public keys (`kty="OKP"`, `crv="Ed25519"`, `alg="EdDSA"`) at `GET /.well-known/jwks.json` and OIDC discovery metadata at `GET /.well-known/openid-configuration`, without exposing private key material.

#### Scenario: Public Key Set & Private Key Protection
- **WHEN** a client or CT 105 `ytlite` fetches `/.well-known/openid-configuration` and `/.well-known/jwks.json`
- **THEN** responses return `200 OK` with `issuer` matching configured `public_origin`, valid Ed25519 JWK public coordinates `(x, kid, crv, alg)`, zero private parameter (`d`), and active signing key loaded from `0600`/`0640` PEM key file.

### Requirement: OAuth2 Authorization Code + Mandatory S256 PKCE (`A4`)

First-party SSO between `baoserver` and registered RPs (`ytlite.example.com`, `cms.example.org/ytlite/`) SHALL execute OAuth2 Authorization Code + `S256` PKCE without wildcards or parent-domain cookies.

#### Scenario: Successful Authorization Code + PKCE Flow via CT 105 LAN Back-Channel
- **WHEN** an active, `ytlite_entitled` browser user visits `/oauth/authorize` with registered `client_id`, exact `redirect_uri`, `state`, and `S256` `code_challenge`, signs in if needed, and receives single-use `code`, followed by CT 105 posting `(code, code_verifier, client_secret)` to `http://192.168.50.12:8443/oauth/token`
- **THEN** `baoserver` verifies client secret + `SHA256(code_verifier) == code_challenge`, atomically marks `oauth_auth_codes.consumed_at`, and returns signed `EdDSA` `id_token` containing immutable `sub = users.user_id`, `role`, `ytlite_entitled`, plus access token valid at `/oauth/userinfo`.

#### Scenario: Replay, Bad Redirect URI, Disabled, or Unentitled User Blocked
- **WHEN** a client replays a consumed `code`, supplies an unregistered `redirect_uri`, omits `code_challenge`, OR authenticates as an unentitled (`ytlite_entitled=0`) or disabled (`disabled_at IS NOT NULL`) member
- **THEN** `baoserver` rejects the request fail-closed (`OAUTH_INVALID_REQUEST` / `OAUTH_INVALID_GRANT` / `OAUTH_ACCESS_DENIED`), minting zero tokens.

### Requirement: Unified Voice Turn Policy & X-Bao-User-Token Propagation (`A5`)

When `[ytlite].member_access == "unified_membership"`, voice turn gating SHALL evaluate device owner `ytlite_entitled` and `disabled_at` state and attach short-lived signed `X-Bao-User-Token` headers on allowed CT 105 `/api/audio/*` requests.

#### Scenario: Unified Membership Voice Gating & Per-User Header Propagation
- **WHEN** a speaker owned by an active user executes `play_audio_program` under `member_access == "unified_membership"`
- **THEN** entitled owners/members receive a short-lived (`<= 60s`) Ed25519 `X-Bao-User-Token` (`sub`, `role`, `devid`, `ytlite_entitled`) alongside `Authorization: Bearer <service_token>` sent to CT 105; unentitled or disabled owners fail closed (`0` CT 105 requests) with localized TTS refusal.

### Requirement: Cross-Repo Integration Contracts (`ytlite` & `wuyangadmin`)

The plan SHALL specify exact deployment and interface contracts with `ytlite` (`ff66f10`) and `wuyangadmin` (CT 509) guaranteeing anonymous Invidious playback without Google OAuth and strict CT 510 port isolation.

#### Scenario: Decoupled Anonymous Invidious Playback & Port Isolation
- **WHEN** `ytlite` authenticates a user via `baoserver` SSO (without linking Google OAuth) and CT 509 publishes `baoserver.example.com`
- **THEN** `ytlite` keys `users/{sub}_blocked.json`, `nav.json`, and local subscriptions by immutable `sub` while streaming via anonymous Invidious (`users/{sub}_google_oauth.json` remains optional), and CT 509 proxies ONLY CT 510 `:8443` while keeping `:80`, `:443`, `:8003`, `:8888`, `:8121`, and `:8200-8202` unreachable externally.

## Acceptance Checks

- `test-vectors.json` (`TV-1..TV-10`): automated coverage across untrusted proxy spoofing rejection, CT 509 rightmost-XFF resolution + Host-Only `__Host-` Secure cookies, schema `v5 -> v6` preservation, `/portal/users` RBAC & last-owner guard, D-13 `QuotaGuard` isolation, Ed25519 JWKS public-only publishing + rotation grace, OAuth2 Auth Code + `S256` PKCE exchange & replay protection, unentitled/invalid redirect rejection, `unified_membership` voice policy + `X-Bao-User-Token` forwarding, and `?next=` open-redirect sanitization.
- Regression & Security Gates (post-implementation): `python3 -m unittest discover -s baoserver/tests -v`, `node --check baoserver/portal/static/app.js && node --check baoserver/portal/static/ytlite.js && node --check baoserver/portal/static/users.js`, `check_vectors.py --server baoserver`, and `python3 scripts/replica/leak_guard.py` (`0` hits).

