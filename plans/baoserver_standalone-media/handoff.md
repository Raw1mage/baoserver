# Handoff: baoserver_standalone-media

## Execution Contract

- Deliver `A1..A5` across `baoserver/core/config.py`, `baoserver/portal/*`, `baoserver/providers/media/*`, `baoserver/agent/*`, `baoserver/edge/nlu.py`, and `baoserver/main.py` strictly adhering to the IDEF0/GRAFCET boundaries, `split: baoserver/portal/web_app.py` (`web_app.py < 900 LOC`), SQLite `v6` schema, RFC 9110 `range_proxy.py` invariants, and fail-closed security contracts in `spec.md` & `data-schema.json`.
- Done is defined by 100% pass across all new and existing unit tests (`test_portal_proxy_split.py`, `test_v6_users_media_prefs.py`, `test_standalone_media_core.py`, `test_personalized_voice_media.py`), `python3 scripts/replica/leak_guard.py` (0 hits), `plan-validate.ts --placeholders block` (PASS, 0 blockers), and post-impl readiness for CT 510 `yt-dlp`+`deno` provisioning and `wuyangadmin` CT 509 nginx rollout.

## Required Reads

- `plans/baoserver_standalone-media/idef0.json` and `plans/baoserver_standalone-media/grafcet.json`
- `plans/baoserver_standalone-media/design.md`, `spec.md`, `data-schema.json`, `errors.md`, `test-vectors.json`
- Existing `baoserver` modules before editing: `baoserver/core/config.py`, `baoserver/portal/{sessions.py,web_app.py,db.py,auth.py,runtime.py,ytlite_admin.py,ytlite_coordinator.py,ytlite_routes.py}`, `baoserver/providers/media/ytlite.py`, `baoserver/agent/{ytlite_tool.py,llm_direct.py}`, `baoserver/edge/nlu.py`, `baoserver/main.py`

## Stop Gates In Force

- **Sign-Off Gate (`DD-1..DD-3`)**: Do NOT edit product code (`baoserver/`, `scripts/`, `server/`) until `pkcs12` signs off `DD-1` (`engine_mode` default), `DD-2` (anti-bot contingency), and `DD-3` (`/portal/media` tab vs `/portal/settings` placement) in `design.md` and dispatches an implementation work order.
- **No Unapproved Side-Effects**: Zero mutations to CT 510, CT 105, CT 509, speaker (`192.168.50.64`), foreign repos (`ytlite`, `wuyangadmin`), `git commit`, or `plan_graduate` without explicit authorization.
- **Cross-Repo Rollout Companion (`wuyangadmin`)**: Dispatch `[BRNS-DISPATCH]` to `wuyangadmin` for CT 509 `edge-nginx` vhost (`baoserver.example.com` -> `http://192.168.50.12:8443`, Let's Encrypt HTTP-01, `client_max_body_size 2m`, auth `limit_req`, host-only HSTS) only during approved deployment.
- **CT 510 Runtime Prereqs (Deployment Phase)**: Install `yt-dlp>=2026.11.23` inside `/opt/baoserver/venv` and deploy single static binary `/usr/local/bin/deno` (`chmod 0755`, verify `deno --version` & `python3 -c 'import yt_dlp'`) alongside `baoserver.toml` updates.

## Execution-Ready Checklist

- [x] `DD-1..DD-3` decisions locked by `pkcs12` in `design.md` (`standalone` default, `hybrid`/`external_ytlite` contingency, `/portal/media` nav tab)
- [x] `idef0.json` and `grafcet.json` validated (`canonical`, 0 errors) and SVGs rendered cleanly
- [x] Monolith splits completed cleanly below 900 LOC (`web_app.py` -> `http_server.py`, `llm_direct.py` -> `llm_prompts.py`, `app.js` -> `portal_common.js`)

## CT 510 Provisioning Checklist (Deployment Phase)

1. **Install Python Extractor (`yt-dlp >= 2026.11.23`)**:
   - `/opt/baoserver/venv/bin/pip install --upgrade "yt-dlp>=2026.11.23"`
   - Verify import & version: `/opt/baoserver/venv/bin/python -c "import yt_dlp; print(yt_dlp.version.__version__)"`
2. **Install Static JS Solver (`/usr/local/bin/deno`)**:
   - Deploy Linux `x86_64` static `deno` binary to `/usr/local/bin/deno` with mode `0755` (`root:root`).
   - Verify execution: `/usr/local/bin/deno --version`
3. **Update Runtime Config (`/etc/baoserver/baoserver.toml` & Restart Service)**:
   - `[portal]`: set `trusted_proxy_ips = ["192.168.50.89"]`, `public_origin = "https://baoserver.example.com"`, `default_ytlite_entitled = true`, `allow_insecure_http_dev = true` (keeps LAN HTTP speaker callbacks working while issuing `__Host-bao_sid; Secure` behind HTTPS CT 509).
   - `[ytlite]`: set `enabled = true`, `engine_mode = "standalone"`, `deno_bin = "/usr/local/bin/deno"`, `ytdlp_cache_ttl_s = 600`, `rss_cache_ttl_s = 300`, `rss_timeout_s = 8.0`, `member_access = "unified_membership"`, `token_file = ""` (not needed unless enabling `hybrid`/`external_ytlite`).
   - Run `systemctl restart baoserver.service` and confirm `/portal/ytlite` live probe reports `deno_ok = true`, `yt_dlp_version`, Atom RSS latency ~50ms, and HTTP 200/206 audio streaming.

## CT 509 `wuyangadmin` Edge-Nginx Rollout Spec (BRNS Dispatch)

- **Target Host**: `CT 509` (`192.168.50.89`) via `[BRNS-DISPATCH]` to `wuyangadmin`.
- **Public Hostname**: `baoserver.example.com` (Cloudflare DNS-only / grey cloud -> `203.0.113.102:80/443` -> CT 509).
- **Upstream Proxy**: `proxy_pass http://192.168.50.12:8443;` (or HTTPS upstream with matching LAN cert), passing:
  - `proxy_set_header Host $host;`
  - `proxy_set_header X-Real-IP $remote_addr;`
  - `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`
  - `proxy_set_header X-Forwarded-Proto $scheme;`
- **Hardening & TLS**:
  - Let's Encrypt HTTP-01 via CT 509 `certbot` (host-only `Strict-Transport-Security: max-age=31536000` on `443` without `includeSubDomains`).
  - `client_max_body_size 2m;`
  - Auth endpoint rate limit (`limit_req` on `/api/portal/auth/login` and `/api/portal/auth/register`).
  - Never expose LAN speaker callback port or HTTP media proxy (`/ainirobot/*` on `:80`) to public edge vhost.
