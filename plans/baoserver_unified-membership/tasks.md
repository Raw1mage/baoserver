# Tasks: baoserver/unified-membership

> Phased implementation checklist derived from `idef0.json` (`A1..A5`) and `design.md` (`DD-1..DD-9`).
> Do NOT start Phase 1 coding until `DD-1..DD-5` are reviewed and signed off by `pkcs12`.

## 0. Design Decision Sign-Off (Owner: pkcs12 / baobao ★main)

- [ ] 0.1 Lock Open Design Decisions `DD-1` (`Host-Only + OAuth2 PKCE + Ed25519 JWKS` vs `Domain=.example.com`), `DD-2` (`ytlite.example.com` anonymous search/playback + login for personal prefs vs full login gate), `DD-3` (optional linked Google OAuth + anonymous Invidious default vs Google OAuth removal), `DD-4` (dual-mode public HTTPS + LAN fallback vs HTTPS-only), and `DD-5` (default `ytlite_entitled` for new `member` accounts) — artifact: design.md

## 1. Phase 1: Trusted Proxy, Dual-Mode Ingress & Session Hardening (A1)

- [ ] 1.1 Add `PortalConfig` settings (`trusted_proxy_ips`, `public_origin`, `idp_key_file`, `default_ytlite_entitled`, `oauth_rate_limit_rpm`) with validation in `baoserver/core/config.py` and safe defaults in `baoserver/config/example.toml` — artifact: baoserver/core/config.py
- [ ] 1.2 Extract leaf module `baoserver/portal/proxy.py` implementing `resolve_client_origin()` (strict `peer_ip in trusted_proxy_ips`, rightmost untrusted `XFF` hop / `X-Real-IP`, `X-Forwarded-Proto` trust boundary) and open-redirect `?next=` sanitizer — artifact: baoserver/portal/proxy.py
- [ ] 1.3 Wire `proxy.py` into `baoserver/portal/sessions.py` and `baoserver/portal/web_app.py` (cookie `Secure`/`__Host-` selection, trusted client IP rate limiting, `?next=` post-login redirect flow) — artifact: baoserver/portal/sessions.py, baoserver/portal/web_app.py

## 2. Phase 2: Schema v6, Owner User Governance & D-13 Isolation (A2)

- [ ] 2.1 Implement idempotent SQLite migration `v5 -> v6` in `baoserver/portal/db.py` (`users.ytlite_entitled`, idempotent `disabled_at` check, `oauth_clients`, `oauth_auth_codes`, `idp_signing_keys`) preserving all existing data — artifact: baoserver/portal/db.py
- [ ] 2.2 Extend `AuthService` and `UserRecord` (`baoserver/portal/auth.py`) with `ytlite_entitled`, invite default propagation, `list_users()`, `update_user_entitlements()`, `disable_user()` + atomic session/auth-code revocation, and last-owner guard — artifact: baoserver/portal/auth.py
- [ ] 2.3 Implement owner-only `/portal/users` UI & `/api/portal/admin/users/*` REST endpoints (`baoserver/portal/users_routes.py`, `baoserver/portal/static/users.js`), owner nav link in `web_app.py`, and `"unified_membership"` option in `ytlite_admin.py` / `ytlite.js` — artifact: baoserver/portal/users_routes.py, baoserver/portal/static/users.js

## 3. Phase 3: Ed25519 JWKS Cryptography & OAuth2/PKCE IdP (A3, A4)

- [ ] 3.1 Implement `baoserver/portal/idp_crypto.py` (`IdpKeyManager`, `0640`/`0600` Ed25519 PEM loader, rotation `verify_only` grace keys, JWKS builder, `EdDSA` OIDC ID token & `X-Bao-User-Token` sign/verify using `cryptography`) — artifact: baoserver/portal/idp_crypto.py
- [ ] 3.2 Implement `baoserver/portal/oauth_routes.py` (`OAuthProviderStore`, `/.well-known/openid-configuration`, `/.well-known/jwks.json`, `/oauth/authorize` PKCE `S256`, `/oauth/token` LAN back-channel + atomic single-use consume, `/oauth/userinfo`, client seed helper/CLI) — artifact: baoserver/portal/oauth_routes.py
- [ ] 3.3 Delegate `/oauth/*` & `/.well-known/*` cleanly and split: baoserver/portal/web_app.py by extracting `HTTPServer`/TLS/CSP server bootstrap (`serve_portal`, `_CSP_HEADER`) into `baoserver/portal/http_server.py` (reducing `web_app.py` from 1110 LOC to `< 900` LOC) with dedicated OAuth rate limiting — artifact: baoserver/portal/web_app.py, baoserver/portal/http_server.py

## 4. Phase 4: Unified Voice Policy, X-Bao-User-Token & Verification (A5)

- [ ] 4.1 Update `resolve_device_owner_info` & `YtliteRuntimeCoordinator` (`runtime.py`, `ytlite_coordinator.py`) + `ytlite_tool.py` + `YtliteClient` (`providers/media/ytlite.py`) to enforce `member_access="unified_membership"` against `owner.ytlite_entitled` / `disabled_at` and attach short-lived `X-Bao-User-Token` headers — artifact: baoserver/portal/ytlite_coordinator.py, baoserver/agent/ytlite_tool.py
- [ ] 4.2 Author comprehensive unit + integration suite `baoserver/tests/test_portal_unified_membership.py` covering `TV-1..TV-10` and `v5 -> v6` migration, update `test_portal_*.py` schema assertions, and verify `unittest`, `node --check`, `check_vectors.py`, and `leak_guard.py` — artifact: baoserver/tests/test_portal_unified_membership.py

## 5. Cross-Repo Rollout Coordination (After `baoserver` Phases 1–4 Land & Deploy)

- [ ] 5.1 Dispatch `ytlite` work order (`commit ff66f10` RP integration per `DD-9` Contract 1: PKCE OAuth2 client, `users/{sub}_*` anonymous Invidious default + optional `users/{sub}_google_oauth.json`, `cms.example.org/ytlite/` `auth:0` removal, `X-Bao-User-Token` audit) — artifact: handoff.md
- [ ] 5.2 Dispatch `wuyangadmin` work order (per `DD-9` Contract 2: Cloudflare DNS-only `baoserver.example.com`, CT 509 `:8443`-only nginx vhost + `certbot` TLS 1.2/1.3 iOS 12 + `client_max_body_size 2m` + `limit_req` + host-only HSTS) — artifact: handoff.md
