# Proposal: baoserver/unified-membership

## Why

Following `baoserver/ytlite-control` (`9bfa2e8`, schema `v5`), the Portal control plane and voice media integration operate cleanly on LAN (`http://192.168.50.12:8443`), but publishing the portal externally at `https://baoserver.example.com/` and unifying authentication across `baoserver` and `ytlite` (`https://ytlite.example.com/` and `cms.example.org/ytlite/`) exposes four structural gaps:

1. **Untrusted Public Proxy Header Handling**: `baoserver/portal/sessions.py:request_is_https()` currently reads `X-Forwarded-Proto` unconditionally and `PortalRouter` uses raw TCP `client_address[0]` for rate limiting (`web_app.py:1044`). Behind CT 509 `edge-nginx` (`192.168.50.89`), untrusted headers could spoof HTTPS status or rate-limit keys unless resolved strictly against an explicit `trusted_proxy_ips` allowlist.
2. **Cookie Blast Radius on `*.example.com`**: `example.com` uses Cloudflare DNS-only across 16+ sibling subdomains (`example.com`, `www`, `bbs`, `beta`, `crm`, `dockers`, `dsm`, `mail`, `photo`, `pve`, `webhd`, `cms`, `note`, `pms`, `raw1mage`, `ytlite`). A parent-domain wildcard cookie (`Domain=.example.com`) would leak `baoserver` session credentials to all 16+ sibling apps and fails cleanly for `cms.example.org/ytlite/`.
3. **No Unified Identity or Member Entitlement Governance**: `ytlite` (`commit ff66f10`) has zero local user accounts, invites, roles, or quotas — storing preferences only by YouTube channel ID (`users/{youtube_channel_id}_*.json`). Meanwhile `portal.db` (`v5`) already manages `users` (`user_id`, `role`, `host_quota_entitled`, `disabled_at`), invite codes, and per-device policy, but lacks `ytlite_entitled` and an owner-only member management UI/API.
4. **Google OAuth Friction vs Anonymous Invidious Playback**: Requiring Google OAuth as primary app login forces every member through Google's 100-user Testing cap and sensitive-scope verification (`youtube.force-ssl`), even though `ytlite` anonymous Invidious search, streaming, downloads, and `/api/audio/*` already work with zero Google OAuth.

## What Changes

Adopt a **Three-Layer Unified Identity & Decoupled Playback Architecture**:
- **Layer 1 — Unified Identity SSOT (`baoserver.example.com`)**: Promote `baoserver/portal` to the authoritative OAuth2/OIDC IdP using `users.user_id` (UUIDv4 PK in `portal.db`) as the immutable `sub` claim, Host-Only `__Host-` session cookies, OAuth2 Authorization Code + `S256` PKCE, and `EdDSA` (Ed25519) JWTs + `/.well-known/jwks.json`.
- **Layer 2 — Anonymous Invidious Playback + `sub`-Scoped User State**: Unified members log into `baoserver` and SSO into `ytlite` to browse/play/queue via anonymous Invidious without touching Google OAuth, while `ytlite` keys personal preferences/subscriptions under immutable `users/{sub}_*.json`. Voice turns under `member_access = "unified_membership"` evaluate owner `ytlite_entitled` and attach short-lived Ed25519 `X-Bao-User-Token` assertions on CT 105 `/api/audio/*` calls.
- **Layer 3 — Optional Linked Google YouTube Credential**: Google OAuth remains a strictly optional, per-user linked credential in `ytlite` (`users/{sub}_google_oauth.json`) only for users who explicitly want live YouTube subscription sync.

## Capabilities

- **New Capabilities**:
  - Trusted reverse-proxy peer resolution (`baoserver/portal/proxy.py`) for CT 509 (`192.168.50.89`) supporting dual-mode public HTTPS (`https://baoserver.example.com`) + LAN fallback (`192.168.50.12:8443`).
  - Ed25519 JWK/JWT cryptography leaf module (`baoserver/portal/idp_crypto.py`) built on existing `cryptography` dependency (zero new packages).
  - OAuth2 Authorization Code + PKCE (`S256`) + OIDC Discovery provider (`baoserver/portal/oauth_routes.py`).
  - SQLite `v5 -> v6` migration (`users.ytlite_entitled`, `oauth_clients`, `oauth_auth_codes`, `idp_signing_keys`) + owner-only `/portal/users` UI & `/api/portal/admin/users/*` REST APIs (`users_routes.py`, `static/users.js`).
  - `member_access = "unified_membership"` voice entitlement check + short-lived `X-Bao-User-Token` forwarding to `ytlite`.
- **Modified Capabilities**:
  - `PortalConfig` (`baoserver/core/config.py`), `SessionStore` (`sessions.py`), `AuthService` (`auth.py`), `PortalRouter` (`web_app.py`), `YtliteTurnPolicy` / `YtliteRuntimeCoordinator` / `YtliteClient`.

## Impact

- **Monolith Avoidance**: New domains extract into clean leaf modules (`proxy.py`, `idp_crypto.py`, `oauth_routes.py`, `users_routes.py`, `static/users.js`), keeping every file compact (`< 1000` LOC).
- **Backward Compatibility**: Existing BYOK LLM/TTS isolation (`QuotaGuard` D-13 `host_quota_entitled`), `[portal].enabled = false` boot mode, CT 510 LAN ports isolation (`:80/:443/:8003/:8888/:8121/:8200-8202`), and service Bearer auth (`YTLITE_SERVICE_TOKENS`) remain intact.
- **Cross-Repo Scope**: This plan specifies exact integration contracts for `ytlite` (`ff66f10`) and `wuyangadmin` (CT 509 ingress) without mutating foreign repositories.
