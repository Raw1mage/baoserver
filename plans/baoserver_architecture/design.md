# Design: baoserver_architecture

## Context

Per `work/baoserver/brownfield-inventory.md` (git `2c8fca47`), `baoserver/` comprises **94 production files (36,972 LOC)** and **37 test files (15,932 LOC, 194 tests)**:
- **11 files > 800 LOC**: `agent/cmsai_hook.py` (1,313), `agent/llm_direct.py` (890), `portal/static/box_controls.js` (881), `core/config.py` (876), `portal/runtime.py` (865), `portal/static/style.css` (859), `portal/static/media_prefs.js` (858), `edge/mqtt_broker.py` (857), `agent/tools/weather.py` (854), `portal/web_app.py` (846), `portal/static/app.js` (827).
- **2 import cycles (`SCC > 1`)**: `baoserver.portal.db <-> baoserver.portal.migrations`, `baoserver.portal.http_server <-> baoserver.portal.web_app`.
- **17 upward cross-layer imports**: `core.media_queue -> providers.media.ytlite`, `agent.hook -> edge`, `agent.ytlite_tool -> portal.media_prefs`, and `edge.{h2asr,h2tts,nlu,mqtt_broker,stubs,zero_ai_dispatch} -> agent/portal`.
- **Portal UX debt**: Redundant `首頁` tab, 2-tier nested `#portal-main-views` -> `#portal-settings-tabs`, 4 `.js-open-vault` jumps, legacy `#llm_provider`, duplicate Owner Invites on Dashboard, and missing Playback Studio / Prev-Next transport.

This architecture decomposes `baoserver/` IDEF0-first (`idef0.json`: `A0` -> `A1..A6` -> `A11..A63`, 135 module entries covering 94/94 brownfield files + 41 new split/studio files) and sequences safe Mode B extraction via `grafcet.json` (`G0` + `G6`).

## Goals / Non-Goals

### Goals
- Eliminate all 11 monoliths (`> 800` LOC -> `<= 800` LOC leaves, `<= 500` LOC facades).
- Break both import cycles (`2 -> 0`) and invert all 17 upward cross-layer imports (`17 -> 0`).
- Separate SSR HTML views from REST route handlers (`views_shell.py`, `views_pages.py`).
- Deliver the 1-Level Flat Tree Portal IA + Pro Playback Studio (`v10`) + Prev/Next hardware/MQTT fix.
- Stabilize `test_v7_mqtt_broker.py` timing race so `194/194+` tests pass consistently.

### Non-Goals
- Modifying `baoserver/` source code or tests during this planning pass.
- Mutating verified/archived historical plans (`baoserver_ytlite-control`, `baoserver_standalone-media`, `baoserver_unified-membership`).

## Decisions

### DD-1: Six-Layer Acyclic Dependency DAG (`A1..A6`)
Enforce strict downward dependencies: `A6` (Portal Views/Routes/Static) -> `A5` (Portal Store/Runtime) -> `A4` (Agent) -> `A3` (Providers) -> `A2` (Edge/MQTT) -> `A1` (Core/Config/Codec/Ops), with `baoserver/main.py` (`<= 350` LOC) as the sole composition root wiring concrete implementations into `edge/ports.py` and `agent` hooks.

### DD-2: Break Both Import Cycles (`SCC > 1` 2 -> 0)
- **`db <-> migrations`**: Extract `table_columns` and `v1..v6` DDL constants into `baoserver/portal/db_schema.py`; `db.py` and `migrations.py` both import `db_schema.py` (acyclic).
- **`http_server <-> web_app`**: `http_server.py` accepts a generic `router_callable` / `PortalRouter` protocol; `web_app.py` (slim REST/page dispatcher) no longer imports `http_server.py` at module import time.

### DD-3: Eliminate All 17 Upward Cross-Layer Imports (17 -> 0)
- Extract `MediaTrack` and `UpstreamAudioStream` from `providers/media/ytlite.py` into `baoserver/core/media_models.py` (fixes `core.media_queue -> providers`).
- Introduce `baoserver/edge/ports.py` (`AgentPort`, `PortalTurnPort`, `MqttStorePort`) injected by `main.py` (eliminates all `edge -> agent/portal` imports across `h2asr.py`, `h2tts.py`, `nlu.py`, `mqtt_broker.py`, `stubs.py`, `zero_ai_dispatch.py`).
- Inject `rules_fn` into `agent/hook.py` and `prefs_port`/`playlist_port` into `agent/ytlite_tool.py` (eliminates `agent -> edge/portal`).

### DD-4: 1-Level Flat Tree Portal IA & Playback Studio Integration (`A6`)
- Fold redundant `首頁` tab into top-left `<a class="brand" href="/portal/">`.
- Flatten `#portal-main-views` + `#portal-settings-tabs` into a **1-Level Flat Sidebar Tree** (`總覽`, `音箱設定`, `遠端遙控與鬧鐘`, `AI 金鑰庫`, `播放清單`, `探索與搜尋`, `播放紀錄`, `頻道與過濾`, `對話紀錄`, owner-only `成員管理` & `系統引擎`).
- Remove all 4 `.js-open-vault` jumps, legacy `#llm_provider`, and duplicate Owner Invites on Dashboard.
- Mount Browser `<audio>` Sticky Mini-Player (`playback_player.js`) in `views_shell.py` so playback persists across peer views.

### DD-5: Old -> New File Refactor Mapping Table (11 Monoliths, Key 501–800 LOC, SSR/Routes)

| Old File (LOC) | Layer | Target Modules (Planned LOC) | Resolution |
| --- | --- | --- | --- |
| `agent/cmsai_hook.py` (1,313) | A41 | `cmsai_hook.py` (<=350 facade), `cmsai_transport.py` (<=350), `cmsai_auth.py` (<=250), `cmsai_normalize.py` (<=350) | Mode B split (<1000 hard cap) |
| `agent/llm_direct.py` (890) | A42 | `llm_direct.py` (<=350 facade), `llm_gemini.py` (<=350), `llm_openai.py` (<=250) | Mode B split |
| `portal/static/box_controls.js` (881) | A63 | `box_controls.js` (<=300), `box_alarms.js` (<=350), `box_timers.js` (<=250), `box_playback_deck.js` (<=350) | Mode B split + Remote Deck |
| `core/config.py` (876) | A11 | `config.py` (<=150 facade), `config_schema.py` (<=300), `config_loader.py` (<=350), `config_secrets.py` (<=150) | Mode B split |
| `portal/runtime.py` (865) | A53 | `runtime.py` (<=380 facade), `runtime_byok.py` (<=200), `runtime_routing.py` (<=200), `runtime_tts.py` (<=150) | Mode B god-object split |
| `portal/static/style.css` (859) | A62 | `style.css` (<=50 entry), `style_base.css` (<=450), `style_studio.css` (<=450) | Mode B CSS split |
| `portal/static/media_prefs.js` (858) | A63 | `media_prefs.js` (<=250), `media_channels.js` (<=350), `media_topics.js` (<=300), `playback_studio.js` (<=750), `playback_player.js` (<=450) | Mode B split + Studio |
| `edge/mqtt_broker.py` (857) | A23 | `mqtt_broker.py` (<=200 facade), `mqtt_codec.py` (<=250), `mqtt_push.py` (<=250), `mqtt_server.py` (<=300) | Mode B split |
| `agent/tools/weather.py` (854) | A43 | `weather.py` (<=400), `weather_parser.py` (<=450) | Mode B split |
| `portal/web_app.py` (846) | A61/A62 | `web_app.py` (<=380 facade), `views_shell.py` (<=250), `views_pages.py` (<=450) | Break `http_server` cycle + SSR split |
| `portal/static/app.js` (827) | A63 | `app.js` (<=350), `curl_parser.js` (<=200), `settings_ctrl.js` (<=350) | Mode B split |
| `edge/nlu.py` (798) | A22 | `nlu.py` (<=200 facade), `nlu_transport.py` (<=250), `nlu_dispatch.py` (<=380), `ports.py` (<=120) | Break upward imports + Prev/Next fix |
| `portal/auth.py` (794) | A52 | `auth.py` (<=500), `auth_hash.py` (<=250) | Extract scrypt + rate limiter |
| `providers/stt/openai_whisper.py` (787) | A31 | `stt/base.py` (<=250), `stt/openai_whisper.py` (<=550) | Extract BaseSttProvider |
| `portal/db.py` (755) | A51 | `db.py` (<=450), `db_schema.py` (<=350), `migrations.py` (<=400 w/ v10) | Break `db <-> migrations` cycle |
| `providers/tts/vertex_gemini.py` (739) | A32 | `tts/vertex_gemini.py` (<=550), `tts/resampler.py` (<=200) | Extract resampler |
| `providers/vertex_transport.py` (720) | A32 | `vertex_transport.py` (<=350 facade), `vertex_http.py` (<=400) | Split HTTP transport |
| `providers/media/standalone.py` (701) | A33 | `standalone.py` (<=250 facade), `ytdlp_client.py` (<=500), `playlist_ingest.py` (<=500) | Split + Playlist Ingestion |
| `main.py` (615) | A13 | `main.py` (<=350 composition root) | Slim wiring |
| `media_prefs_routes.py` / `ytlite_routes.py` / `users_routes.py` | A61/A62 | REST-only routes in A61 + SSR templates moved to `views_pages.py` in A62 | Separate SSR from REST |

### DD-6: Plan Consolidation Matrix (`plans/baoserver*`)

| Plan Package | Current State | Disposition under `baoserver_architecture` |
| --- | --- | --- |
| `plans/baoserver` | legacy (no `.state.json`) | Historical baseline; superseded by `baoserver_architecture` IDEF0 code map. |
| `plans/baoserver_ytlite-control` | `verified` | Preserved intact (historical evidence). |
| `plans/baoserver_standalone-media` | `verified` | Preserved intact (historical evidence). |
| `plans/baoserver_unified-membership` | `archived` | Preserved intact (archived). |
| `plans/baoserver_web-portal` | `implementing` | Remaining 6 open tasks absorbed into Waves 1–5; close out after Wave 5. |
| `plans/baoserver_multi-tenant-layering` | `implementing` | `T1..T9` landed; `T10` (`OPENCODE-ext-client-gemini-cli-pool`) tracked alongside Wave 6. |
| `plans/baoserver_playback-studio` | `planned` | Preserved as domain spec; execution waves (`W1..W4`) absorbed cleanly into Waves 1, 2, 4, 5. |

## Risks / Trade-offs

- **Regression risk during 94-file modularization**: Mitigated by thin re-export facades (`config.py`, `cmsai_hook.py`, `llm_direct.py`, `runtime.py`, `nlu.py`, `mqtt_broker.py`, `web_app.py`) and running the full 194+ test suite after every wave.
- **Test timing flake in `test_v7_mqtt_broker.py:326`**: Addressed upfront in Wave 0 by replacing fixed sleeps with deterministic socket readiness polling.

## Critical Files

- `plans/baoserver_architecture/idef0.json` — Canonical SSOT code map (135 entries across `A1..A6`, `A11..A63`)
- `work/baoserver/brownfield-inventory.md` & `work/baoserver/brownfield-metrics.json` — Pre-change baseline (`94` files / `36,972` LOC)
- `baoserver/core/config.py`, `baoserver/edge/{mqtt_broker,nlu}.py`, `baoserver/agent/{cmsai_hook,llm_direct,tools/weather}.py`, `baoserver/portal/{runtime,db,web_app}.py`, `baoserver/portal/static/{box_controls,media_prefs,app}.js`, `baoserver/portal/static/style.css` — 11 primary Mode B decomposition targets
