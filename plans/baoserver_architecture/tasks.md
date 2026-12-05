# Tasks: baoserver_architecture

## Tasks

### Wave 0 — Baseline Lock & Test Flake Fix
- [x] W0-1: Fix timing race in `baoserver/tests/test_v7_mqtt_broker.py:326` (`test_tv9_tls_mqtt_auth_subscribe_pushprotocol_and_isolation`) using deterministic socket/session readiness polling so `python3 -m unittest discover -s baoserver/tests` passes `194/194`. artifact: baoserver/tests/test_v7_mqtt_broker.py

### Wave 1 — A1 Core Contracts, Config & Entrypoint (`core/`, `codec/`, `ops/`, `main.py`)
- [x] W1-1: split: baoserver/core/config.py — Extract `config_schema.py`, `config_loader.py`, `config_secrets.py` (`<= 350` LOC each), keeping `config.py` as `<= 150` LOC facade. artifact: baoserver/core/config.py
- [x] W1-2: Extract `MediaTrack` and `UpstreamAudioStream` into `baoserver/core/media_models.py` to break `core.media_queue -> providers.media.ytlite` upward import. artifact: baoserver/core/media_models.py
- [x] W1-3: Upgrade `baoserver/core/media_queue.py` (`play_mode`, `insert_next`, `append`, `reorder`, `jump_to`, `remove`, SQLite hydration). artifact: baoserver/core/media_queue.py
- [x] W1-4: split: baoserver/main.py — Slim composition root to `<= 350` LOC wiring `A1..A6` and Protocol ports. artifact: baoserver/main.py

### Wave 2 — A2 Edge/MQTT & A3 Stateless Providers
- [x] W2-1: Create `baoserver/edge/ports.py` (`AgentPort`, `PortalTurnPort`, `MqttStorePort`) and invert all `edge -> agent/portal` upward imports (`h2asr.py`, `h2tts.py`, `nlu.py`, `mqtt_broker.py`, `stubs.py`, `zero_ai_dispatch.py`). artifact: baoserver/edge/ports.py
- [x] W2-2: split: baoserver/edge/nlu.py — Extract `nlu_transport.py` (fixing `next_command`/`previous_command`/`key_next`/`key_previous`/`auto_next` & `reportStatus`) and `nlu_dispatch.py`, keeping `nlu.py` `<= 200` LOC facade. artifact: baoserver/edge/nlu.py
- [x] W2-3: split: baoserver/edge/mqtt_broker.py — Extract `mqtt_codec.py`, `mqtt_push.py` (with generalized `action=13` `/text-asr/v1` helper), and `mqtt_server.py`, keeping `mqtt_broker.py` `<= 200` LOC facade. artifact: baoserver/edge/mqtt_broker.py
- [x] W2-4: split: baoserver/providers/vertex_transport.py — Extract `vertex_http.py`, `tts/resampler.py` (from `vertex_gemini.py`), and `stt/base.py` (from `openai_whisper.py`). artifact: baoserver/providers/vertex_transport.py
- [x] W2-5: split: baoserver/providers/media/standalone.py — Extract `ytdlp_client.py`, add `playlist_ingest.py` (`PL...`/`RD...`/M3U/channel playlists), and add next-track pre-warming to `range_proxy.py`. artifact: baoserver/providers/media/standalone.py

### Wave 3 — A4 Agent Runtime, Prompts & Tools (`agent/`)
- [x] W3-1: split: baoserver/agent/cmsai_hook.py — Decompose `1,313` LOC monolith into `cmsai_transport.py`, `cmsai_auth.py`, `cmsai_normalize.py`, and `<= 350` LOC `cmsai_hook.py` facade. artifact: baoserver/agent/cmsai_hook.py
- [x] W3-2: split: baoserver/agent/llm_direct.py — Extract `llm_gemini.py` and `llm_openai.py`, keeping `llm_direct.py` `<= 420` LOC facade. artifact: baoserver/agent/llm_direct.py
- [x] W3-3: split: baoserver/agent/tools/weather.py — Extract `weather_parser.py` (`<= 450` LOC). artifact: baoserver/agent/tools/weather.py
- [x] W3-4: Decouple `agent/hook.py` from `edge` and `agent/ytlite_tool.py` from `portal.media_prefs` via injected ports; add voice playlist & play-mode synergy. artifact: baoserver/agent/ytlite_tool.py

### Wave 4 — A5 Portal Store, Runtime Facade & SQLite v10
- [x] W4-1: Break `db <-> migrations` cycle by extracting `baoserver/portal/db_schema.py`; implement `apply_v10_migration` (`media_playlists`, `media_playlist_items`, `device_playback_state`, `media_play_history`) and `baoserver/portal/playlists.py`. artifact: baoserver/portal/playlists.py
- [x] W4-2: split: baoserver/portal/runtime.py — Extract `runtime_byok.py`, `runtime_routing.py`, `runtime_tts.py`, keeping `runtime.py` `<= 380` LOC facade. artifact: baoserver/portal/runtime.py
- [x] W4-3: Extract `baoserver/portal/auth_hash.py` from `auth.py` (`794` LOC) and wire 1-click playlist track -> `box_alarms` ringtone in `box_controls.py`. artifact: baoserver/portal/auth_hash.py

### Wave 5 — A6 1-Level Flat Tree Portal, SSR/REST Split & Playback Studio
- [x] W5-1: split: baoserver/portal/web_app.py — Break `http_server <-> web_app` cycle; extract SSR into `views_shell.py` (1-Level Flat Sidebar Tree + Brand Logo Home `<a class="brand" href="/portal/">` + Sticky Mini-Player mount) and `views_pages.py` (removing SSR strings from `users_routes.py`, `media_prefs_routes.py`, `ytlite_routes.py`, and duplicate Owner Invites from Dashboard). artifact: baoserver/portal/web_app.py
- [x] W5-2: split: baoserver/portal/static/style.css — Split into `style_base.css` and `style_studio.css` (`<= 450` LOC each). artifact: baoserver/portal/static/style_base.css
- [x] W5-3: split: baoserver/portal/static/app.js — Extract `curl_parser.js` and `settings_ctrl.js`; remove `.js-open-vault` jumps and legacy `#llm_provider`. artifact: baoserver/portal/static/app.js
- [x] W5-4: split: baoserver/portal/static/box_controls.js — Extract `box_alarms.js`, `box_timers.js`, and new `box_playback_deck.js` (`#box-mqtt-remote-card` Now-Playing Deck). artifact: baoserver/portal/static/box_controls.js
- [x] W5-5: split: baoserver/portal/static/media_prefs.js — Extract `media_channels.js`, `media_topics.js`, and add `playlist_routes.py` + `playback_studio.js` + `playback_player.js` (zero `innerHTML`, all `< 800` LOC). artifact: baoserver/portal/static/media_prefs.js

### Wave 6 — Smoke Verification, Gate Audit & Before/After Delta Ledger
- [x] W6-1: Run runtime smoke instantiation of every facade (`BaoConfig`, `PortalRuntime`, `PortalRouter`, `MqttDownlinkBroker`, `MediaRouterClient`, `CmsaiHookAgent`, `LlmDirectAgent`) and verify `194+/194+` unit tests pass. artifact: work/baoserver/after-metrics.json
- [x] W6-2: Verify `0` files `> 800` LOC, `0` import cycles, `0` upward imports, `plan-sync.ts` clean, `plan-validate.ts --placeholders block` 0 blockers, and publish measured before/after delta ledger to `gdrive:products/cmsai/metrics/`. artifact: work/baoserver/delta-ledger.md
