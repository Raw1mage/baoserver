# Design: baoserver/unified-membership

## Context

This specification builds directly atop deployed `baoserver` commit `9bfa2e8` (`schema_migrations v5`, owner-only `/portal/ytlite` control plane) and incorporates verified cross-repo findings:
- **Network & Reverse Proxy (`wuyangadmin ★main`, `wo=ARCH-wuyangadmin-baoserver-sob-domain`)**: `example.com` uses Cloudflare DNS-only (`Proxied = NO`). Traffic enters `Client -> 203.0.113.102:80/443 -> asusrouter DNAT -> CT 509 edge-nginx (192.168.50.89) -> 192.168.50.12:8443` (strictly isolating `:80/:443/:8003/:8888/:8121/:8200-8202` on LAN/loopback). CT 509 preserves `Host`, `X-Real-IP`, appends to `X-Forwarded-For` (`$proxy_add_x_forwarded_for`), and forwards `X-Forwarded-Proto`. Sixteen sibling subdomains exist on `*.example.com` (`www`, `bbs`, `beta`, `crm`, `dockers`, `dsm`, `mail`, `photo`, `pve`, `webhd`, `cms`, `note`, `pms`, `raw1mage`, `ytlite`, apex).
- **Media Backend (`ytlite ★main`, `wo=ARCH-unified-ytlite-baoserver-membership`, `commit ff66f10`)**: `ytlite` runs on CT 105 (`192.168.50.41:1214`) with no local membership database (`users/{channel_id}_*.json`), provides anonymous Invidious search/streaming/audio extraction (`/api/audio/*` under `YTLITE_SERVICE_TOKENS` + `PeerCaptureMiddleware`) with no Google OAuth needed, and currently exposes `cms.example.org/ytlite/` under `auth: 0` + shared `gauth.json`.
- **Local Identity SSOT (`baoserver`, `db.py v5`)**: `portal.db` manages `users` (`user_id TEXT PRIMARY KEY` UUIDv4, `username`, `role` `owner|member`, `host_quota_entitled`, `created_at`, `disabled_at`), `sessions`, `invite_codes`, `devices` (`devid`, `owner_user_id`), and `ytlite_settings`. `sessions.py` issues `__Host-bao_sid` when HTTPS is detected, and `baoserver/agent/ytlite_tool.py:resolve_turn_ytlite_policy` provides the extensible policy hook from `ytlite-control` `DD-1`.

## Goals / Non-Goals

**Goals**
- Publish `https://baoserver.example.com/` safely behind CT 509 (`192.168.50.89`) while rejecting spoofed `X-Forwarded-*` headers from untrusted peers and preserving dual-mode LAN administration (`192.168.50.12:8443`).
- Establish `baoserver.example.com` as the sole Identity Provider (`IdP`) with immutable `sub = portal.db users.user_id`, zero sibling-subdomain cookie leakage, full **iOS 12 Safari PWA** compatibility, and seamless support for both `ytlite.example.com` and `cms.example.org/ytlite/`.
- Decouple unified app login + anonymous Invidious playback from optional Google YouTube OAuth so members avoid Google's 100-user Testing cap and sensitive-scope barriers.
- Extend SQLite (`v5 -> v6`) and `/portal/users` owner controls for `ytlite_entitled`, active/disabled lifecycle, and `member_access = "unified_membership"` voice enforcement with signed `X-Bao-User-Token` forwarding.

**Non-Goals**
- Using `Domain=.example.com` wildcard cookies (explicitly rejected in `DD-1` trade-off analysis).
- Modifying `QuotaGuard` D-13 BYOK rules (`host_quota_entitled` stays strictly separate from `ytlite_entitled`).
- Adding external PyPI JWT/OIDC packages (`cryptography` Ed25519 already exists in the `baoserver` venv).
- Exposing `/ainirobot/*`, `:8121`, `:8003`, or `:8888` to the public internet, or mutating foreign repos (`ytlite`, `wuyangadmin`) within this plan execution.

## Architecture (Derived 1:1 from `idef0.json` `A1..A5`)

```mermaid
flowchart LR
  Ext["Client / CT 509 (192.168.50.89)"] -->|HTTPS + X-Forwarded-*| A1["A1 proxy.py & sessions.py"]
  A1 -->|Verified IP & Origin| A2["A2 db.py v6, auth.py & users_routes.py"]
  A1 -->|Client IP Rate-Limit & Issuer| A4["A4 oauth_routes.py & web_app.py"]
  A2 -->|User Claims & ytlite_entitled| A3["A3 idp_crypto.py (Ed25519 JWKS/JWT)"]
  A2 -->|oauth_clients & pkce codes| A4
  A3 -->|ID Token & JWKS| A4
  A4 -->|Auth Code / OIDC / JWKS| RP["CT 105 ytlite RP & Web Browser"]
  A2 -->|Device Owner Entitlement| A5["A5 ytlite_tool.py & coordinator"]
  A3 -->|60s X-Bao-User-Token| A5
  A5 -->|Bearer + X-Bao-User-Token| YT["CT 105 /api/audio/*"]
```

| IDEF0 Activity | Functional Responsibility | Leaf / Existing Modules | GRAFCET Steps |
|---|---|---|---|
| `A1` Enforce Trusted Proxy & Public Ingress | Peer-verified `X-Real-IP` / rightmost untrusted `XFF` / `X-Forwarded-Proto`, `__Host-` Secure cookies, canonical issuer check | `baoserver/core/config.py`, `baoserver/portal/proxy.py`, `baoserver/portal/sessions.py` | `S0`, `S1.S10`, `S1.S12`, `S1.S13` |
| `A2` Manage Unified Schema, Users & Entitlements | SQLite `v5 -> v6`, `users.ytlite_entitled`, `oauth_*` & key tables, owner `/portal/users` UI & APIs | `baoserver/portal/db.py`, `baoserver/portal/auth.py`, `baoserver/portal/users_routes.py`, `baoserver/portal/static/users.js` | `S1.S11.S112` |
| `A3` Sign Ed25519 JWKS & Issue IdP Tokens | Dedicated Ed25519 key loading/rotation (`kid`), `/.well-known/jwks.json`, `EdDSA` ID tokens & `X-Bao-User-Token` | `baoserver/portal/idp_crypto.py` | `S1.S11.S111`, `S2.S21` |
| `A4` Serve OAuth2 Auth Code + PKCE Flow | `/oauth/authorize`, `/oauth/token` (LAN back-channel + S256), `/oauth/userinfo`, `/.well-known/openid-configuration` | `baoserver/portal/oauth_routes.py`, `baoserver/portal/web_app.py` | `S1`, `S1.S11.S110`, `S1.S11.S111` |
| `A5` Propagate Identity to Voice & `ytlite` | `member_access = "unified_membership"` policy check + short-lived `X-Bao-User-Token` forwarding to CT 105 | `baoserver/agent/ytlite_tool.py`, `baoserver/portal/ytlite_coordinator.py`, `baoserver/providers/media/ytlite.py` | `S2.S20`, `S2.S21`, `S2.S22`, `S2.S23` |

## Decisions

### Open Design Decisions (`DD-1`..`DD-5` — Awaiting `pkcs12` Sign-Off)

- **DD-1 (OPEN): Cross-Origin SSO Mechanism (`Host-Only Cookies + OAuth2 Auth Code + PKCE + Ed25519 JWKS` vs `Domain=.example.com` Cookie)**
  - *Option A (Recommended)*: **Host-Only `__Host-` Cookies + OAuth2 Authorization Code + `S256` PKCE + Ed25519 (`EdDSA`) ID Tokens / JWKS** with CT 105 <-> CT 510 LAN back-channel code exchange (`http://192.168.50.12:8443/oauth/token`).
    - *Security*: Zero cookie leakage to the 16+ sibling `*.example.com` hosts (`bbs`, `beta`, `www`, `dsm`, `pve`, `mail`, `crm`, etc.). Browser only sends `baoserver` session cookie to exact host `baoserver.example.com`.
    - *iOS 12 Safari PWA & Multi-Domain*: Standard top-level 302 navigation works natively in iOS 12 Safari PWA (`SameSite=Lax` + no third-party iframe cookies) AND supports `cms.example.org/ytlite/` across different root domains!
  - *Option B*: Shared parent cookie `Domain=.example.com`.
    - *Rejected Risk*: Browsers attach `.example.com` cookies on every request to all 16+ sibling subdomains, turning any XSS/compromise or HTTP endpoint on `bbs`/`beta`/`www`/legacy NAS portals into a full `baoserver` admin session takeover, and completely fails to authenticate `cms.example.org/ytlite/`.

- **DD-2 (OPEN): `ytlite.example.com` Web UI Access Policy**
  - *Option A (Recommended — Matches Product Framing)*: **Anonymous search & anonymous Invidious playback permitted on `ytlite.example.com`**, while personal preferences (`blocked`, `nav`, local channel subscriptions), downloads, AI Studio features, and `cms.example.org/ytlite/` require unified `baoserver` SSO login (verifying `ytlite_entitled=true`).
  - *Option B*: **Strict full login gate** on ALL `ytlite.example.com` & `cms.example.org/ytlite/` routes before even loading search/player UI (unauthenticated visitors immediately redirected to `https://baoserver.example.com/oauth/authorize`).

- **DD-3 (OPEN): Google YouTube OAuth Role on `ytlite`**
  - *Option A (Recommended)*: **Decoupled optional linked credential (`Layer 3`)**. Primary `ytlite` login uses `baoserver` SSO; anonymous Invidious search/playback/downloads + `users/{sub}_*` local channel subscriptions work immediately with zero Google OAuth. Users wanting live YouTube subscription sync can optionally connect Google OAuth under `users/{sub}_google_oauth.json`.
  - *Option B*: **Remove Google OAuth entirely** from `ytlite`, migrating exclusively to anonymous Invidious + `users/{sub}_subs.json`.

- **DD-4 (OPEN): Public `baoserver.example.com` vs LAN `192.168.50.12:8443` Access Mode**
  - *Option A (Recommended)*: **Dual-mode access** — `https://baoserver.example.com` (via CT 509 setting `X-Forwarded-Proto: https`) serves `__Host-` `Secure` cookies and public `public_origin` OIDC issuer, while LAN direct access (`http://192.168.50.12:8443`) remains available via `allow_insecure_http_dev = true` as emergency admin fallback when WAN/CT 509 is down (rejecting OAuth flows initiated from non-canonical origins when strict public issuer is required).
  - *Option B*: **HTTPS-only via `baoserver.example.com`** (set `allow_insecure_http_dev = false` and enforce TLS/HSTS exclusively; CT 510 LAN access only via SSH tunnel).

- **DD-5 (OPEN): Default `ytlite_entitled` for Newly Invited `member` Accounts**
  - *Option A (Recommended)*: **`ytlite_entitled = 1` (enabled by default)** when a `member` registers via invite code (`default_ytlite_entitled = true` in `[portal]`), since anonymous Invidious consumes local homelab bandwidth rather than Google API/LLM paid quota, with immediate owner revocation toggle in `/portal/users`.
  - *Option B*: **`ytlite_entitled = 0` (disabled by default)** — `owner` must explicitly enable `ytlite_entitled` per `member` in `/portal/users` (or per invite option) before the member can access `ytlite` SSO or voice playback under `unified_membership`.

### Architecture Decisions (`DD-6`..`DD-9`)

- **DD-6: Trusted Reverse Proxy & Public Ingress Hardening (`A1`)**
  - Add `PortalConfig` fields in `baoserver/core/config.py`: `trusted_proxy_ips: list[str] = ["192.168.50.89"]`, `public_origin: str = ""`, `idp_key_file: str = ""`, `default_ytlite_entitled: bool = True`, `oauth_rate_limit_rpm: int = 30`.
  - Implement `resolve_client_origin(headers, remote_ip, is_tls_conn, trusted_proxy_ips, public_origin)` in `baoserver/portal/proxy.py`:
    - If `remote_ip` matches any CIDR/IP in `trusted_proxy_ips` (default `192.168.50.89`): extract client IP by preferring rightmost non-trusted hop in `X-Forwarded-For` (mitigating client-prepended spoofed `XFF` ahead of nginx `$proxy_add_x_forwarded_for`), falling back to `X-Real-IP`; trust `X-Forwarded-Proto` (`https` vs `http`).
    - If `remote_ip` is NOT in `trusted_proxy_ips`: completely ignore `X-Forwarded-For`, `X-Real-IP`, `X-Forwarded-Proto`, and `X-Forwarded-Host`! Use raw `remote_ip` and `is_tls_conn`.
  - Replace blind `X-Forwarded-Proto` trust in `baoserver/portal/sessions.py:request_is_https` and raw `self.client_address[0]` rate-limit keys in `baoserver/portal/web_app.py` with `resolve_client_origin(...)`.
  - Support safe relative `?next=` post-login redirect paths (explicitly rejecting `//evil`, scheme prefixes, or backslashes, preserving open-redirect immunity) so `/oauth/authorize?...` seamlessly resumes after login on `/portal/login`.

- **DD-7: SQLite Schema `v5 -> v6` & Owner User Governance (`A2`)**
  - Idempotent migration `_apply_v6_migration` in `baoserver/portal/db.py`:
    - `ALTER TABLE users ADD COLUMN ytlite_entitled INTEGER NOT NULL DEFAULT 1` (and backfill existing `owner` rows to `1`, `member` rows per default or `1`, idempotently checking `disabled_at` already created in `v1`).
    - Create `oauth_clients` (`client_id TEXT PRIMARY KEY`, `client_name`, `client_secret_hash`, `redirect_uris_json`, `first_party INTEGER NOT NULL DEFAULT 1`, `allowed_scopes_json`, `enabled INTEGER NOT NULL DEFAULT 1`, `created_at`). Seed default `ytlite-web` client declaratively via config/CLI rather than hardcoding secrets in code.
    - Create `oauth_auth_codes` (`code_hash TEXT PRIMARY KEY`, `client_id`, `user_id`, `redirect_uri`, `scope`, `nonce`, `code_challenge`, `code_challenge_method TEXT NOT NULL DEFAULT 'S256'`, `expires_at`, `consumed_at NULL`, `created_at`) with index on `expires_at`.
    - Create `idp_signing_keys` (`kid TEXT PRIMARY KEY`, `alg TEXT NOT NULL DEFAULT 'EdDSA'`, `public_jwk_json`, `status TEXT NOT NULL DEFAULT 'active'` (`active|verify_only|retired`), `created_at`, `expires_at NULL`) for key metadata & rotation visibility (private key stays ONLY in `0640`/`0600` PEM file `/etc/baoserver/portal-idp-ed25519.pem`, never in SQLite!).
  - Implement `/portal/users` + `/api/portal/admin/users` & `/api/portal/admin/users/{user_id}` in `baoserver/portal/users_routes.py` + `static/users.js`:
    - Strictly `owner`-only (`403 PORTAL_OWNER_REQUIRED`), CSRF-validated, zero-`innerHTML` DOM rendering.
    - Guards: cannot disable self or remove the last active `owner`; disabling a user (`disabled_at != NULL`) immediately sets `revoked_at` on all active rows in `sessions` and deletes unused `oauth_auth_codes` for that `user_id`.
    - **D-13 Isolation Guarantee**: `QuotaGuard` continues gating host LLM/TTS strictly on `host_quota_entitled`; toggling `ytlite_entitled` NEVER grants host cmsgw LLM/TTS quota.

- **DD-8: Ed25519 JWKS, OAuth2 Auth Code + PKCE & Token Lifecycle (`A3`, `A4`)**
  - `baoserver/portal/idp_crypto.py` uses `cryptography.hazmat.primitives.asymmetric.ed25519.Ed25519PrivateKey` + `Ed25519PublicKey` (zero external dependencies) with Base64URL encoding and `kid` SHA-256 thumbprint (`crv="Ed25519"`, `kty="OKP"`, `use="sig"`, `alg="EdDSA"`).
  - Private key loading uses `check_secret_file(cfg.portal.idp_key_file)` (`0600` or `0640`); in ephemeral unit tests an in-memory generated Ed25519 key can be injected cleanly.
  - Endpoints in `baoserver/portal/oauth_routes.py`:
    - `GET /.well-known/openid-configuration` & `GET /.well-known/jwks.json` (CORS `Cache-Control: max-age=300` public metadata, never exposes private key bytes).
    - `GET /oauth/authorize`: validates `response_type=code`, registered `client_id`, exact `redirect_uri` match (never substring/wildcard match!), `code_challenge` + `code_challenge_method=S256` (`400 OAUTH_INVALID_REQUEST` if missing — PKCE mandatory!). If no active session cookie, 302 redirects to `/portal/login?next=<encoded /oauth/authorize?...>`. If `disabled_at IS NOT NULL`, refuses cleanly. If user has `role != 'owner'` and `not user.ytlite_entitled`, fails closed redirecting with `error=access_denied` (or rendering localized refusal banner). First-party RPs (`first_party=1`) issue atomic 60s `oauth_auth_codes` row (`code_hash = sha256(code)`) and 302 redirect to `redirect_uri?code=...&state=...`.
    - `POST /oauth/token`: confidential client auth (`client_secret` constant-time HMAC/PBKDF2/SHA-256 hash verify) + PKCE `S256` `code_verifier` check + atomic SQL `UPDATE oauth_auth_codes SET consumed_at = ? WHERE code_hash = ? AND consumed_at IS NULL AND expires_at > ?` (replay returns `400 OAUTH_INVALID_GRANT`). Issues `id_token` (`EdDSA` JWT with `iss`, `sub=user.user_id`, `aud=client_id`, `exp=now+300`, `iat`, `nonce`, `username`, `role`, `ytlite_entitled`) + opaque short-lived access token or scoped token for `/oauth/userinfo`. Note: `oauth/token` accepts CT 105 LAN back-channel (`http://192.168.50.12:8443/oauth/token`) directly without CSRF cookie (authenticated via `client_secret` + PKCE `code_verifier`).
    - `GET /oauth/userinfo`: validates `Authorization: Bearer <access_token>` and returns fresh `sub`, `username`, `role`, `ytlite_entitled`, `disabled: false` from SQLite (fail-closed 401 if user disabled post-login).

- **DD-9: Voice Runtime Policy & Cross-Repo Contracts (`A5` + `ytlite` + `wuyangadmin`)**
  - **baoserver Voice Policy (`A5`)**: Add `"unified_membership"` to allowed `member_access` values (`"owner_only" | "all_users" | "unified_membership"`). When `"unified_membership"`:
    - Device owned by active `owner` -> permitted (`sub=owner.user_id`, `role='owner'`).
    - Device owned by active `member` -> permitted ONLY if `owner.ytlite_entitled == True`; if `False` or user `disabled_at IS NOT NULL`, fail-closed (`0` upstream CT 105 requests, spoken refusal).
    - Unbound / `legacy_mode` device -> governed safely (denied unless explicitly legacy-exempted or bound).
    - When permitted, `YtliteRuntimeCoordinator` mints short-lived (`60s`) Ed25519 JWT `X-Bao-User-Token` (`sub`, `role`, `devid`, `ytlite_entitled`, `aud="ytlite-audio-api"`) and attaches it alongside `Authorization: Bearer <service_token>` on `YtliteClient` `/api/audio/search` and `/api/audio/{video_id}` calls. Raw headers/tokens remain scrubbed on errors.
  - **Cross-Repo Contract 1 — `ytlite` (`commit ff66f10` RP Integration)**:
    1. Configure `BAO_IDP_ISSUER="https://baoserver.example.com"`, `BAO_IDP_INTERNAL_BASE="http://192.168.50.12:8443"`, `BAO_OIDC_CLIENT_ID`, `BAO_OIDC_CLIENT_SECRET`, and `BAO_USER_AUTH_MODE="unified"`.
    2. Browser initiates PKCE OAuth2 login against `https://baoserver.example.com/oauth/authorize`; `ytlite` backend on CT 105 exchanges `code` + `code_verifier` directly over LAN `http://192.168.50.12:8443/oauth/token` and verifies Ed25519 signature via `http://192.168.50.12:8443/.well-known/jwks.json`.
    3. `ytlite` keys personal preferences/subscriptions/nav under `users/{sub}_*.json` using immutable `sub` claim; Layer 2 anonymous Invidious works with zero Google OAuth; optional Google OAuth links under `users/{sub}_google_oauth.json`.
    4. Remove `auth: 0` bypass on `cms.example.org/ytlite/` once dual redirect URIs (`https://ytlite.example.com/auth/baoserver/callback` + `https://cms.example.org/ytlite/auth/baoserver/callback`) are registered in `oauth_clients`.
    5. CT 105 `/api/audio/*` keeps `YTLITE_SERVICE_TOKENS` + `PeerCaptureMiddleware` IP allowlist and optionally verifies `X-Bao-User-Token` via cached JWKS for per-`sub` rate limiting and audit logging.
  - **Cross-Repo Contract 2 — `wuyangadmin` (CT 509 Ingress & DNS Rollout)**:
    1. Cloudflare DNS (`example.com`): `A baoserver -> 203.0.113.102`, `Proxied = NO` (DNS-only grey cloud).
    2. CT 509 nginx vhost (`baoserver.example.com.conf`):
       - `ssl_protocols TLSv1.2 TLSv1.3; http2 on;` + HTTP-01 `/etc/nginx/snippets/acme-to-rawdb.conf` + default OpenSSL TLS 1.2 ciphers (iOS 12 Safari PWA compatible).
       - `proxy_pass http://192.168.50.12:8443;` exposing ONLY Web Portal + OAuth2 endpoints (CT 510 `:80/:443/:8003/:8888/:8121/:8200-8202` stay strictly isolated on LAN/loopback).
       - Pass `Host $host`, `X-Real-IP $remote_addr`, `X-Forwarded-For $proxy_add_x_forwarded_for`, `X-Forwarded-Proto $scheme`, `proxy_read_timeout 60s`.
       - `client_max_body_size 2m;` (overriding global `0;`).
       - Per-vhost `limit_req` on `/api/portal/auth/*` and `/oauth/authorize` / `/oauth/token`.
       - Security headers: `Strict-Transport-Security "max-age=31536000"` (**NO `includeSubDomains`** so sibling `*.example.com` hosts are unaffected!).
    3. Acceptance Criteria: `curl -I https://baoserver.example.com/portal/login -> 200`, `https://baoserver.example.com/.well-known/jwks.json -> 200`, `https://baoserver.example.com/api/portal/admin/users -> 401`, `/healthz` stays unreachable externally while passing internally on CT 510 `:8121`.

## Critical Files

| File Path | Action | Role & Monolith Control |
|---|---|---|
| `baoserver/core/config.py` | Modify | Extend `PortalConfig` (`trusted_proxy_ips`, `public_origin`, `idp_key_file`, `default_ytlite_entitled`, `oauth_rate_limit_rpm`) |
| `baoserver/portal/proxy.py` | Create | Leaf helper for trusted proxy IP/XFF/proto resolution & `?next=` sanitizer (`A1`) |
| `baoserver/portal/sessions.py` | Modify | Use `proxy.resolve_client_origin()` for `__Host-` Secure cookie behavior (`A1`) |
| `baoserver/portal/db.py` | Modify | Idempotent `v5 -> v6` migration (`users.ytlite_entitled`, `oauth_*`, `idp_signing_keys`) (`A2`) |
| `baoserver/portal/auth.py` | Modify | Extend `UserRecord` & `AuthService` with `ytlite_entitled`, listing, entitlement edits & disable revocation (`A2`) |
| `baoserver/portal/users_routes.py` | Create | Owner-only `/portal/users` SSR page & `/api/portal/admin/users/*` endpoints (`A2`) |
| `baoserver/portal/static/users.js` | Create | Zero-`innerHTML` ES module UI for user & entitlement governance (`A2`) |
| `baoserver/portal/idp_crypto.py` | Create | Pure Ed25519 key loader, rotation grace JWKS serializer & JWT signer/verifier (`A3`) |
| `baoserver/portal/oauth_routes.py` | Create | `/oauth/authorize`, `/oauth/token`, `/oauth/userinfo`, `/.well-known/*` handlers & PKCE store (`A4`) |
| `baoserver/portal/http_server.py` | Create | Split HTTPServer/TLS/CSP server plumbing out of `baoserver/portal/web_app.py` (`< 250` LOC) (`A4`) |
| `baoserver/portal/web_app.py` | Modify & Split | Thin `PortalRouter` delegating to leaf route modules (`split: baoserver/portal/web_app.py` drops 1110 -> `< 900` LOC) (`A4`) |
| `baoserver/agent/ytlite_tool.py` | Modify | Support `member_access="unified_membership"` & short-lived `X-Bao-User-Token` callback (`A5`) |
| `baoserver/portal/ytlite_coordinator.py` | Modify | Check owner `ytlite_entitled`/`disabled_at` and mint 60s `X-Bao-User-Token` (`A5`) |
| `baoserver/providers/media/ytlite.py` | Modify | Forward optional `X-Bao-User-Token` on CT 105 `/api/audio/*` requests (`A5`) |

## Risks / Trade-offs

- **Spoofed Proxy Headers on Direct LAN Access**: If someone sends forged `X-Forwarded-Proto: https` directly to CT 510 `:8443`, blind trust would let HTTP traffic bypass `Secure` cookie logic or fake client IPs. *Mitigation*: Strict `peer_ip in trusted_proxy_ips` check (`proxy.py`) ignores forwarded headers completely from any non-CT-509 peer.
- **Ed25519 Key Rotation Breaking Live Sessions on CT 105**: Immediate key deletion invalidates active in-flight tokens or cached JWKS on `ytlite`. *Mitigation*: Retain previous verification key with `status='verify_only'` in `/.well-known/jwks.json` during rotation grace period (`>= 1h`).
- **Stale Entitlement After Owner Revocation**: User logged into `ytlite` earlier retains local RP session after owner toggles `ytlite_entitled=0` or disables user. *Mitigation*: Disabling immediately revokes `sessions` rows and fails `GET /oauth/userinfo` + voice `X-Bao-User-Token` + `resolve_turn_ytlite_policy` checks synchronously; `ytlite` caches entitlement check with bounded TTL (`<= 5 min`) or re-checks `/oauth/userinfo` on privileged actions.
- **OAuth Redirect / CSRF Confusion**: Open redirect on `?next=` or PKCE bypass. *Mitigation*: Exact `redirect_uri` string equality against `oauth_clients.redirect_uris_json`, mandatory `S256` `code_challenge`, and strict local path-only `?next=` sanitization.
