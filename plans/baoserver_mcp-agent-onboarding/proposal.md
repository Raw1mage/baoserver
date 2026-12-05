# Proposal: baoserver_mcp-agent-onboarding

## Why

- Configuring `baoserver` via manual backend API keys, `cURL` command parsing (`curl_parser.js`), and multi-field vault forms creates high friction for users who already run their own AI assistants (OpenCode, Claude Code, Codex, Cursor, etc.).
- Adopting SOB's proven **1->2->3 MCP Agent Onboarding** pattern lets a user log into `/portal/`, issue a scoped one-time `bao_` Bearer token in 3 clicks, paste a natural-language prompt into their own external Agent, and have that Agent self-orient via tokenless skills, manage devices/playlists/alarms over Streamable HTTP (`/portal/mcp`), and optionally take over live speaker voice turns behind NAT with zero inbound firewall ports.

## Original Requirement Wording (Baseline)

- "users log in -> get a 1->2->3 issued MCP connection/prompt -> their own external Agent connects over MCP to self-configure, operate devices/playlists/alarms, and optionally take over speaker voice turns (NAT-friendly outbound bridge)."

## Requirement Revision History

- 2026-12-05: Initial specification package created via `plan-init.ts`, IDEF0 (`A0` -> `A1..A4`) and GRAFCET (`G0` + `G3`) modeled, validated, and rendered before prose.
- 2026-12-05 (`[BRNS-AMEND wo=IMP-mcp-agent-w1]`): Remove all non-clickable sidebar headings (`音箱與 AI`, `Playback Studio`, `系統與紀錄`), keep `/` focused cleanly without dumping full settings/onboarding panels, enforce strict per-sidebar-item focused views ("sidebar click shows only that item"), and make the sidebar collapsible / collapsed by default (full-screen main view, aligned with CMSAI sidebar design).
- 2026-12-05 (`[BRNS-DISPATCH wo=SPEC-ui-singleview-and-br1205]`): Complete global Portal single-view IA audit (`/portal/`, `/portal/settings`, `/portal/media`, `/portal/history`, `/portal/users`, `/portal/ytlite`), enforce strict `syncMediaHashSection()` visibility toggling on `/portal/media`, and specify the full `BR_20261205_media-recent-videos-not-rendered` fix (RC-1/RC-2/RC-3: remove collapsed `<details>` wrapper, auto-scroll `#media-preview-box` into view, render interactive track rows with `試聽`, `投放音箱`, checkbox multi-select, and single/batch `+ 加入播放清單` calling `POST /api/portal/playlists/{pid}/items` + refreshing `playback_studio.js`).
- 2026-12-05 (`[BRNS-DISPATCH wo=SPEC-cmsai-collapsible-sidebar]`): Adopt CMSAI-aligned collapsible full-screen sidebar (`DD-7`, `T4d`, `TV-9`): default collapsed (`opened: false, pinned: false`, zero-width off-canvas so `<main>` is 100% full screen with zero FOUC under CSP `script-src 'self'`), single unified `768px` breakpoint, fixed `44px` top-left toggle header, Pin button (`>= 768px` push vs overlay drawer), `baoserver.portal.sidebar.v1` `localStorage` persistence, auto-close + touch/dropdown/overflow guards, extracted into `baoserver/portal/static/sidebar_nav.js` (`<= 180` LOC) to keep `portal_common.js` (`448` LOC) and `app.js` well under budget.

## Effective Requirement Description

1. **Track A — Portal 1->2->3 Onboarding Wizard, SQLite `v11` & Progressive Simplification**: Add `portal_agents`, `agent_credentials` (HMAC-SHA256 only), `agent_device_bindings` (`device_locked=true` default), and `agent_voice_leases` in `v11`; enforce 5-min step-up reauth on sensitive mutations; mount `/portal/agents` in a collapsible flat clickable sidebar with zero non-clickable group titles (`?v=19`, collapsed by default for full-screen main content); enforce focused per-sidebar-item views; provide Step 1/2/3 one-time reveal (`Cache-Control: no-store`, memory-only closure) with Tab 1 ("直接貼給 AI 助理") & Tab 2 ("進階 JSON 設定") + management table.
2. **Track B — Multi-Tenant Streamable HTTP MCP Endpoint (`/portal/mcp`)**: Serve `POST` / `GET` SSE (`20s` keepalive + `Last-Event-ID`) / `DELETE` at `/portal/mcp` with `Mcp-Session-Id`, strict Bearer-only auth (`401` on cookies or `?token=`), tokenless skill/guide endpoints (`/portal/mcp/skill/onboarding`, `baoserver://skill/onboarding`), and `devid`-scoped tools.
3. **Track C — Voice Agent Takeover Bridge over MCP**: Define a narrow `VoiceBridgePort` in `baoserver/core/voice_bridge.py` (`0` upward imports) implemented by `baoserver/portal/voice_broker.py`, allowing an outbound MCP agent to lease a `devid`, wait via SSE or `bao_wait_voice_turn(timeout_seconds=55)`, and reply via `bao_reply_voice_turn` — with deterministic fallback to `llm_direct`/`cmsai_hook` on disconnect or timeout, plus a live `voice_agent_bound` indicator on Device Deck.

## Scope

### IN
- SQLite `v11` schema (`data-schema.json`), Track A/B/C architecture (`design.md`), modular file layout (`<= 800` LOC each, `0` SCC cycles, `0` upward imports), error codomain (`errors.md`), observability (`observability.md`), test vectors (`test-vectors.json`), and phased `tasks.md`.

### OUT
- Modifying `baoserver/` source/test files during this planning pass.
- Reading foreign repositories (`/home/user/projects/sob`).

## Non-Goals

- Exposing plaintext `bao_` tokens after the Step 3 one-time reveal modal closes, or embedding tokens in skill/guide documents.
- Requiring inbound public ports on the user's Agent machine (100% outbound NAT-friendly MCP client -> `baoserver`).

## Constraints

- Every new/modified `.py` and `.js` file MUST stay `<= 800` LOC (prefer `200–450`), `0` SCC cycles, `0` upward imports, zero `innerHTML` in JS, zero secret leaks (`leak_guard.py`).
- Strict Web-vs-MCP auth isolation: cookie routes reject/strip `Authorization` (`401`); `/portal/mcp` rejects cookies & `?token=` (`401`).

## What Changes

- Adds `v11` migration (`migrations.py`), `portal/agents.py`, `portal/agent_routes.py`, `portal/mcp_auth.py`, `portal/mcp_tools.py`, `portal/mcp_server.py`, `portal/voice_broker.py`, `core/voice_bridge.py`, `portal/static/agents.js`, and wires them in `views_shell.py`, `views_pages.py`, `settings_page.py`, `http_server.py`, `web_app.py`, `runtime.py`, `llm_slot_dispatch.py`, `box_playback_deck.js`, `main.py`.

## Capabilities

### New Capabilities
- `mcp-agent-onboarding-wizard`: 1->2->3 onboarding wizard, HMAC-SHA256 `bao_` tokens, step-up reauth, and management table.
- `streamable-http-mcp-server`: Multi-tenant `/portal/mcp` with `Mcp-Session-Id`, SSE push, tokenless skill resources, and `devid`-scoped tools.
- `mcp-voice-takeover-bridge`: NAT-friendly outbound voice turn takeover with lease/heartbeat and deterministic fallback.

### Modified Capabilities
- `portal-navigation-and-settings`: Removes all non-clickable `.nav-group-title` headings (`音箱與 AI`, `Playback Studio`, `系統與紀錄`), adds flat sidebar leaf `AI 代理連線` (`?v=19`), enforces strict single-view IA across `/portal/`, `/portal/settings`, and `/portal/media`, and tucks legacy manual API/`cURL` under "進階手動設定（傳統 API）".
- `playback-studio-channel-curation`: Fixes `BR_20261205_media-recent-videos-not-rendered` so `"查看近期影片"` renders immediately visible interactive track rows with `試聽`, `投放音箱`, multi-select checkboxes, and single/batch `+ 加入播放清單` curation.
- `agent-turn-dispatch`: Checks `VoiceBridgePort` before cloud LLM and falls back cleanly on timeout/disconnect.

## Impact

- Affected modules: `core/voice_bridge.py`, `agent/llm_slot_dispatch.py`, `portal/{migrations,agents,agent_routes,mcp_auth,mcp_tools,mcp_server,voice_broker,views_shell,views_pages,settings_page,http_server,web_app,runtime}.py`, `portal/static/{agents,app,sidebar_nav,media_channels,media_prefs,box_playback_deck}.js`, `portal/static/style_base.css`, `main.py`.
