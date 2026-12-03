# Tasks: baoserver/ytlite-control

> Phased implementation tasks derived from `idef0.json` (`A1..A5`) and `design.md` (`DD-1..DD-7`).
> Do NOT start Phase 1 coding until `DD-1`, `DD-2`, and `DD-3` are signed off by `pkcs12`.

## 0. Design Decision Sign-Off (Owner: pkcs12 / baobao ★main)

- [ ] 0.1 Lock open Design Decisions `DD-1` (default `member_access`), `DD-2` (canonical `/api/portal/admin/ytlite/*` vs `/api/portal/ytlite/*`), and `DD-3` (kill-switch queue handling & default probe depth) — artifact: design.md

## 1. Phase 1: Schema v5, Config Extension & Encrypted Token Store (A2)

- [ ] 1.1 Extend `YtliteConfig` in `baoserver/core/config.py` with backward-compatible optional fields (`skip_live`, `min_duration_s`, `max_duration_s`, `auto_next_enabled`, `announce_track_title`, `member_access`, `probe_rate_limit_rpm`) and TOML validation — artifact: baoserver/core/config.py
- [ ] 1.2 Add idempotent SQLite migration `v4 -> v5` (`ytlite_settings`, `ytlite_audit_log`) in `baoserver/portal/db.py` preserving all existing tables/rows — artifact: baoserver/portal/db.py
- [ ] 1.3 Implement `baoserver/portal/ytlite_admin.py` (`YtliteSettingsStore`, `EffectiveYtliteConfig`, SSRF metadata-host + numeric bounds validators, `ByokCrypto` `AAD="system:ytlite_token"` encryption/masking/revert, audit log writes) — artifact: baoserver/portal/ytlite_admin.py

## 2. Phase 2: Thread-Safe Hot-Reload, Filters & Queue Inspector (A3, A4, A5)

- [ ] 2.1 Enhance `YtliteClient` (`baoserver/providers/media/ytlite.py`) with atomic runtime config reload, dual token resolver (`file` mtime cache vs encrypted override callback), live/duration track filters, and `probe_stream_head` helper — artifact: baoserver/providers/media/ytlite.py
- [ ] 2.2 Extend `MediaQueueManager` (`baoserver/core/media_queue.py`) with `list_queues()`, `clear_device(devid)`, `clear_all()`, `update_limits(ttl_s, max_devices, max_tokens)`, and `stats()` keeping full backward compatibility — artifact: baoserver/core/media_queue.py
- [ ] 2.3 Wire `YtliteRuntimeCoordinator` across `baoserver/main.py` (`ytlite_media_proxy` dynamic 503/stream gate + portal reload binding) and `baoserver/portal/runtime.py` (telemetry counters, probe executor, queue admin, device role enrichment) — artifact: baoserver/main.py, baoserver/portal/runtime.py
- [ ] 2.4 Extract ytlite tool/policy execution into `baoserver/agent/ytlite_tool.py` and wire minimal runtime hooks in `baoserver/agent/llm_direct.py` (`DirectGeminiAgent`) + `baoserver/edge/nlu.py` (`dispatch_turn`) — artifact: baoserver/agent/ytlite_tool.py, baoserver/edge/nlu.py

## 3. Phase 3: Owner-Only Portal UI, RBAC Routes & Verification (A1)

- [ ] 3.1 Implement `/portal/ytlite` SSR page and `/api/portal/admin/ytlite/*` RBAC/CSRF/rate-limited handlers in `baoserver/portal/ytlite_routes.py`, plus minimal owner nav + route delegation + `_ALLOWED_STATIC["ytlite.js"]` in `baoserver/portal/web_app.py` — artifact: baoserver/portal/ytlite_routes.py
- [ ] 3.2 Implement `initYtlitePage()` in dedicated ES module `baoserver/portal/static/ytlite.js` (zero `innerHTML`, `createElement`/`textContent` only), register bootstrap call in `app.js`, and style in `style.css` (`?v=5`) — artifact: baoserver/portal/static/ytlite.js, baoserver/portal/static/style.css
- [ ] 3.3 Write comprehensive unit + HTTP integration test suite `baoserver/tests/test_portal_ytlite_control.py` covering `TV-1..TV-10` and schema `v4 -> v5` migration, update `test_portal_*.py` schema version expectations, and verify zero regression across `test_ytlite_media.py`, `node --check`, `check_vectors.py`, and `leak_guard.py` — artifact: baoserver/tests/test_portal_ytlite_control.py
