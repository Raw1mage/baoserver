# Design: baoserver_mcp-agent-onboarding

## Context

In the post-Wave-6 `baoserver/` codebase (`cc94256`, all modules modularized under `baoserver_architecture`), the Portal already has:
- **1-Level Flat Sidebar Tree** (`baoserver/portal/views_shell.py:183-238`, `?v=18`) with `音箱與 AI`, `Playback Studio`, and `系統與紀錄` groups.
- **SQLite `v10`** (`baoserver/portal/migrations.py:243`) with `users`, `devices`, `device_settings`, `user_credentials`, `media_playlists`, `box_alarms`, `box_timers`, `mqtt_devices`.
- **Layered Dependency DAG** (`core <- edge <- providers <- agent <- portal`, composition root `baoserver/main.py`, `edge/ports.py` Protocol injection).
- **Agent Dispatch Seam** (`baoserver/agent/llm_slot_dispatch.py`, `baoserver/agent/llm_direct.py:360`).

Currently, external AI integration requires users to manually copy `cURL` commands or configure BYOK slots in `/portal/settings` (`settings_page.py`, `curl_parser.js`). This design replaces that tedious workflow with SOB's **1->2->3 MCP Agent Onboarding** + **Streamable HTTP `/portal/mcp`** + **NAT-friendly Outbound Voice Takeover Bridge**, derived 1:1 from `idef0.json` (`A1..A4`) and `grafcet.json` (`G0` + `G3`).

## Goals / Non-Goals

### Goals
- Deliver 1->2->3 MCP Agent Onboarding (`/portal/agents`) with HMAC-SHA256 `bao_` tokens, single-step authenticated cookie+CSRF issuance (no forced password re-entry), one-time reveal closure, and progressive simplification of legacy `cURL`/manual API UI.
- Deliver multi-tenant Streamable HTTP `/portal/mcp` (`Mcp-Session-Id`, SSE push w/ `20s` keepalive & `Last-Event-ID`, blocking `bao_wait_voice_turn(timeout_seconds=55)`), tokenless skill resources, and strict Web-vs-MCP auth isolation.
- Deliver NAT-friendly Voice Agent Takeover over MCP (`core/voice_bridge.py` + `portal/voice_broker.py`) with deterministic fallback to `llm_direct`/`cmsai_hook` and live Device Deck status.
- Maintain strict module discipline (`<= 800` LOC, `0` SCC cycles, `0` upward imports, zero `innerHTML`, zero secret leaks).

### Non-Goals
- Editing `baoserver/` source or test files during this planning pass.
- Reading `/home/user/projects/sob` or any foreign repository.

## Decisions

### DD-1: Track A — SQLite `v11` Schema, HMAC Tokens & Cookie+CSRF Single-Step Issuance (`A1`)
- `apply_v11_migration` in `baoserver/portal/migrations.py` adds `portal_agents`, `agent_credentials`, `agent_device_bindings`, and `agent_voice_leases`.
- `baoserver/portal/agents.py` (`<= 450` LOC) issues `bao_` + 32B `secrets.token_urlsafe(32)` tokens, persists only `HMAC-SHA256(pepper, token)` + `token_prefix` (for display), and verifies via `hmac.compare_digest`.
- Authenticated browser `SessionContext` + CSRF users create, rename, scope-edit, enable/disable, rotate, and revoke agents directly in `/api/portal/agents/*` without a forced password re-entry gate (`POST /api/portal/agents/reauth` and `AgentStore.require_reauth()` remain non-blocking backward-compatible helpers).
- Deleting an agent, unbinding/transferring a `devid`, or disabling/deleting a user atomically cascades to revoke `agent_credentials` and `agent_voice_leases`.

### DD-2: Track A — Dual-Entry `/portal/agents` Wizard, Pure Clickable Sidebar & Per-Item Focused Views (`A1`)
- **Pure Clickable Flat Sidebar (`views_shell.py`)**: Delete all non-clickable sidebar group titles (`音箱與 AI`, `Playback Studio`, `系統與紀錄` / `.nav-group-title`); render only clickable `.nav-leaf` links including `AI 代理連線` (`/portal/agents`), bumping static assets to `?v=19`.
- **Per-Sidebar-Item Focused Rendering (`"sidebar點到什麼才顯示什麼"`, zero full-page dumps)**:
  - **Main Page (`/portal/`)**: Keep `#onboarding-details` collapsed by default on SSR (no giant 4-step panel wall on main view unless user clicks `＋ 配對另一台音箱` / expands `<summary>` or has zero devices), focusing `/` on the user's bound device grid.
  - **`/portal/settings` vs `/portal/settings?section=ai`**:
    - `音箱設定 & 遠端遙控` (`/portal/settings` default `section="box"`): Shows ONLY device status, remote control deck (`#routing-card`, `#box-mqtt-remote-card`, `#box-playback-deck`), `#panel-zero-ai`, `#panel-tts`, `#panel-mqtt`, and save bar `#settings-form`; hides `#settings-section-ai` (`hidden`).
    - `AI 對話與金鑰連線` (`/portal/settings?section=ai`): Hides `#settings-section-box` (`hidden`); shows ONLY the primary **"使用 MCP 代理連線（推薦）"** entry linking to `/portal/agents`, followed by legacy `#panel-llm` & `#byok-card` (including `cURL` parser) tucked inside a collapsed `<details id="legacy-manual-api-details" class="legacy-details">` ("進階手動設定（傳統 API）") without breaking existing DOM IDs or saved configs.
  - **`/portal/media?section=playlists|discover|play-history|prefs`**: Each Studio sidebar link (`播放清單`, `探索與搜尋`, `播放紀錄`, `頻道與過濾`) navigates to its focused `?section=...` and hides the other 3 sections via `hidden` both at SSR and dynamically on `hashchange`/`load` in `media_prefs.js` + `app.js`.
- `baoserver/portal/static/agents.js` (`<= 550` LOC, pure DOM, zero `innerHTML`) implements:
  - **Step 1**: `display_name` (1–40 chars) directly (internal UUIDs hidden; no forced password confirmation input).
  - **Step 2**: Select user-owned `devid`(s) (`device_locked=true` checked by default) + capability scopes (`read`, `control`, `media`, `alarms`, `voice_takeover`).
  - **Step 3**: One-Time Reveal (`Cache-Control: no-store`, memory-only JS closure cleared on `pagehide`/modal close):
    - **Tab 1 ("直接貼給 AI 助理", default)**: Copy-paste natural-language prompt containing MCP URL (`https://<origin>/portal/mcp`), one-time `bao_...` token, bound device(s), capability summary, and tokenless public skill URL (`https://<origin>/portal/mcp/skill/onboarding`).
    - **Tab 2 ("進階 JSON 設定")**: Standard `mcpServers` JSON snippet.
  - **Management Table**: `Name | Status | Credential | Device Scope | Voice Binding | Created | Actions` (rotate, rename, adjust scope, enable/disable, delete).

### DD-3: Track B — Streamable HTTP `/portal/mcp` & Web-vs-MCP Isolation (`A2`, `A4`)
- `baoserver/portal/mcp_server.py` (`<= 450` LOC) handles:
  - `POST /portal/mcp`: JSON-RPC 2.0 (`initialize`, `tools/list`, `tools/call`, `resources/list`, `resources/read`), issuing/validating `Mcp-Session-Id`.
  - `GET /portal/mcp`: SSE stream (`Content-Type: text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`) with `20s` keepalive comments and `Last-Event-ID` ring-buffer replay.
  - `DELETE /portal/mcp`: Terminates `Mcp-Session-Id` and releases any active voice lease held by that session.
- `baoserver/portal/mcp_auth.py` (`<= 250` LOC) enforces **Bearer-only** auth on `/portal/mcp`: rejects browser cookies or `?token=` query params with `401`. Conversely, `http_server.py` rejects/strips `Authorization: Bearer ...` on Web UI cookie routes (`401`).
- **Reverse-Proxy Prerequisite**: Documented for CT 509 `edge-nginx` (`proxy_buffering off;`, `proxy_read_timeout 3600s;` on `location /portal/mcp`).
- **Tokenless Skill/Guide**: `GET /portal/mcp/skill/onboarding` and MCP resource `baoserver://skill/onboarding` return credential-free instructions using `<YOUR_PORTAL_ISSUED_TOKEN>`.

### DD-4: Track B — Scoped MCP Tool Catalog (`A2`)
All tools in `baoserver/portal/mcp_tools.py` (`<= 450` LOC) validate `agent_ctx.user_id`, `devid in agent_ctx.allowed_devids` (when `device_locked=true`), and required scope:
- `bao_list_devices`, `bao_get_device_settings`, `bao_update_device_settings`
- `bao_manage_playlists` (list/create/add_items/remove_items/import_url), `bao_control_playback` (play_playlist/next/prev/pause/play_mode)
- `bao_manage_alarms` (list/create/update/delete/sync)
- `bao_tts_broadcast(devid, text)`
- `bao_acquire_voice_lease(devid)`, `bao_release_voice_lease(devid)`, `bao_wait_voice_turn(timeout_seconds=55)` (re-validates live auth & lease on every wake), `bao_reply_voice_turn(turn_id, text, play_url?, action?)`

### DD-5: Track C — Voice Agent Takeover Bridge & Deterministic Fallback (`A3`, `A4`)
- **Strict Layering Preservation**: `baoserver/core/voice_bridge.py` (`<= 180` LOC) defines `VoiceBridgePort` (`Protocol`) + `VoiceTurnRequest` / `VoiceTurnResponse` dataclasses with zero imports from `edge`/`agent`/`portal`.
- `baoserver/portal/voice_broker.py` (`<= 350` LOC) implements `VoiceBridgePort` inside `portal/`, managing exclusive per-`devid` voice leases (`agent_voice_leases`), pushing pending speaker turns to the leased MCP session's SSE queue + waking `bao_wait_voice_turn`, and resolving futures when `bao_reply_voice_turn` arrives.
- **Routing & Fallback (`agent/llm_slot_dispatch.py`)**: Before invoking `llm_direct` / `cmsai_hook`, check `voice_bridge.has_active_lease(devid)`. If leased, await `voice_bridge.dispatch_turn(..., timeout_s=min(deadline_s, 8.0))`. If the external agent replies in time, return its `TurnReply` (text + optional `play_url` / `CommandAction`). If the agent disconnects, lease expires, or `timeout` fires, fall back deterministically to the device's configured `llm_direct` / `cmsai_hook` (or a brief spoken fallback notice if `llm_slot_id="none"`).
- **Device Deck Status (`box_playback_deck.js`)**: Renders a live `MCP 語音代理接管中 (<agent_name>)` badge when `voice_agent_bound` is true.

### DD-6: Global Portal Single-View IA, Non-Clickable Title Removal & `BR_20261205` Channel Preview Fix (`A1` / UI)
- **Non-Clickable Sidebar Group Title Removal (`views_shell.py:195-215`, `style_base.css:43`)**:
  - Remove all three non-clickable `.nav-group-title` headings (`音箱與 AI`, `Playback Studio`, `系統與紀錄`) so the sidebar contains **only** clean, clickable `.nav-leaf` links (`AI 代理連線`, `音箱設定 & 遠端遙控`, `AI 對話與金鑰連線`, `播放清單`, `探索與搜尋`, `播放紀錄`, `頻道與過濾`, `對話紀錄`, and owner-only `家庭成員`, `媒體服務維護`).
  - *Collapsible UX*: Specified in `DD-7` below (CMSAI-aligned collapsible full-screen sidebar).
- **Global Portal Single-View Page Audit (`"主頁面不要全量顯示，sidebar 點到什麼才顯示什麼"`)**:
  - `/portal/` (`views_pages.py:66-122`, `dashboard.js`): Remove default `open` attribute on `<details id="onboarding-details">` so `/` focuses on `#device-grid` cleanly (auto-open only when 0 devices or user clicks `＋ 配對另一台音箱`).
  - `/portal/settings` (`settings_page.py:36-202`, `settings_ctrl.js`): Split into `#settings-section-box` (`section=box`, default) and `#settings-section-ai` (`?section=ai` / `#byok-card`); show only the clicked section and hide the other with `.hidden`.
  - `/portal/media` (`views_pages.py:187-233`, `media_prefs.js`, `app.js:66-79, 105`): Fix `BR_20261205` RC-3 by adding `syncMediaHashSection()` invoked on `DOMContentLoaded` and `hashchange`, showing **only** the active section (`#playlists` default, `#discover`, `#play-history`, or `#prefs`) and hiding the other three with `.hidden`.
  - `/portal/history` (`views_pages.py:125-144`), `/portal/users` (`views_pages.py:147-166`), and `/portal/ytlite` (`views_pages.py:236-298`): Verified single-domain pages; keep as-is without cross-domain dumps.
- **`BR_20261205_media-recent-videos-not-rendered` Fix (RC-1 & RC-2 in `media_channels.js`)**:
  - **RC-1 (Immediate Visibility)**: Remove the collapsed `<details class="legacy-details">` wrapper in `renderPreview()` (`media_channels.js:62-82`); render the `#media-preview-box` video list directly open and call `previewBox.scrollIntoView({ behavior: "smooth", block: "nearest" })` after rendering so loaded videos are immediately visible in the user's viewport.
  - **RC-2 (Interactive Track Curation)**: Replace plain-text `<li>` items (`media_channels.js:77-79`) with interactive track rows containing:
    - Multi-select checkbox + batch toolbar (`全選 / 取消全選`, target playlist `<select>` populated from `GET /api/portal/playlists`, and `"已選加入播放清單"` button).
    - Per-track `試聽` (`BaoStickyPlayer.playBrowserTrack`), `投放音箱` (`POST /api/portal/devices/{devid}/playback/play`), and `+ 加入播放清單` (`POST /api/portal/playlists/{pid}/items`).
    - Invoke `onPlaylistMutated` callback (`media_prefs.js` -> `studioCtrl.reloadPlaylists()`) after any add so `#playlists` updates immediately.
  - Keep `media_channels.js` `<= 520` LOC (extract small DOM helper if approaching `520` LOC) and zero `innerHTML`.

### DD-7: CMSAI-Aligned Collapsible Full-Screen Sidebar (`A1` / UI)
- **Zero-Width Collapsed Default & CSP-Safe Anti-FOUC (`views_shell.py`, `style_base.css`)**:
  - Default SSR/CSS state is **collapsed off-canvas** (`opened: false, pinned: false`, **0px** layout width — no permanent 64px rail), so `<main class="portal-main flex-1 min-w-0">` spans **100% full screen** on initial paint with zero layout flash under `baoserver`'s strict CSP `script-src 'self'` (no inline `<script>`).
  - Preference persisted in `localStorage` key `baoserver.portal.sidebar.v1` (`{ "pinned": boolean }`). On load, `sidebar_nav.js` only auto-opens the sidebar on desktop (`window.innerWidth >= 768`) when `pinned === true`.
- **Single Unified `768px` Breakpoint & Drawer vs Pin-Push (`style_base.css`, `views_shell.py`)**:
  - Use **one unified breakpoint (`768px`)** for both toggle visibility and drawer/push behavior.
  - Fixed minimal Top Header (`44px` height) with left-aligned sidebar toggle `<button id="sidebar-toggle-btn" aria-expanded="false" aria-controls="portal-sidebar" aria-label="切換導航側邊欄">` + brand link (`小豹音箱管理`), keeping the toggle button in a fixed top-left position whether collapsed or open.
  - Inside expanded `<aside id="portal-sidebar">`: header includes **Pin 釘選 button** (`id="sidebar-pin-btn"`, `aria-pressed="false"`, shown on desktop `>= 768px` only).
    - `pinned === false` (default): overlay drawer (`position: fixed`, `260px` width on desktop / `100vw` `max-width: 320px` on mobile, `transform` `200ms ease-out`, backdrop `#portal-sidebar-backdrop` below drawer `z-index`).
    - `pinned === true` on desktop (`>= 768px`): sidebar shifts into `flex: 0 0 260px` (`shrink-0`), pushing `<main class="portal-main">` (`flex: 1 1 auto; min-width: 0; overflow-x: hidden`).
- **Auto-Close & CMSAI Pitfall Guards (`baoserver/portal/static/sidebar_nav.js`, `<= 180` LOC, zero `innerHTML`)**:
  - Extract sidebar toggle/pin/backdrop/auto-close logic into `baoserver/portal/static/sidebar_nav.js` (registered in `views_shell._ALLOWED_STATIC` + `?v=19`) so `portal_common.js` (`448` LOC) stays untouched and `app.js` stays `<= 155` LOC.
  - Clicking `#portal-sidebar-backdrop` OR clicking inside `<main>` while unpinned automatically closes the drawer (`opened = false`), checking first for any open dropdown/select inside the drawer before closing.
  - Clicking any `.nav-leaf` link in the sidebar automatically closes the unpinned drawer (including mobile hash navigation).
  - Derive active highlight strictly from `window.location.pathname + window.location.hash` (never store active route in `localStorage`).
  - Never call `.focus()` automatically on sidebar toggle or navigation (prevents soft keyboard popup on touch devices).
  - Lock horizontal overflow: `min-width: 0; overflow-x: hidden` on `<main>`, `overflow-y: auto` inside `<aside id="portal-sidebar">`.

## Risks / Trade-offs

- **60s reverse-proxy idle timeout on SSE / long-poll**: Mitigated by `20s` SSE keepalive comments, `bao_wait_voice_turn(timeout_seconds=55)` (< 60s), and CT 509 `proxy_read_timeout 3600s` + `proxy_buffering off`.
- **Voice turn timeout vs speaker 12s `final_time_out`**: Mitigated by bounding `VoiceBridgePort.dispatch_turn` wait (`<= 8.0s`) so fallback to `llm_direct` or spoken notice completes inside the speaker's audio window.
- **Module LOC ceiling (`<= 800` LOC)**: Splitting Track A/B/C across `agents.py`, `agent_routes.py`, `mcp_auth.py`, `mcp_tools.py`, `mcp_server.py`, `voice_broker.py`, `core/voice_bridge.py`, and `static/agents.js` keeps every file `<= 550` LOC.

## Critical Files

All existing modified files were measured via `wc -l` at git HEAD `cc94256` and stay well below the `550–800` LOC ceiling after additions:

| File | Current LOC | Planned Delta / Target LOC | Exact Hook / Anchor |
| --- | ---: | ---: | --- |
| `baoserver/core/voice_bridge.py` | *(new)* | `<= 180` | `VoiceBridgePort` Protocol, `VoiceTurnRequest`, `VoiceTurnResponse` (`0` upward imports) |
| `baoserver/portal/migrations.py` | `365` | `+120 -> ~485` | `apply_v11_migration` wired into `run_migrations` at `L325-339` after `v10` (`L243`) |
| `baoserver/portal/agents.py` | *(new)* | `<= 450` | `AgentStore`, HMAC-SHA256 `bao_` tokens, `require_reauth()` (300s window), cascade revoke |
| `baoserver/portal/agent_routes.py` | *(new)* | `<= 350` | `/api/portal/agents/*` (`Cache-Control: no-store`) & `/portal/agents` SSR |
| `baoserver/portal/mcp_auth.py` | *(new)* | `<= 250` | Bearer-only HMAC auth (`401` on cookies / `?token=`) |
| `baoserver/portal/mcp_tools.py` | *(new)* | `<= 450` | `devid`-scoped tools & tokenless `baoserver://skill/onboarding` |
| `baoserver/portal/mcp_server.py` | *(new)* | `<= 450` | Streamable HTTP `/portal/mcp` (`Mcp-Session-Id`, `20s` SSE keepalive, `Last-Event-ID`) |
| `baoserver/portal/voice_broker.py` | *(new)* | `<= 350` | `VoiceBridgeBroker` (`agent_voice_leases`, `bao_wait_voice_turn`, `bao_reply_voice_turn`) |
| `baoserver/portal/views_shell.py` | `258` | `+27 -> ~285` | Add `"agents.js"` & `"sidebar_nav.js"` to `_ALLOWED_STATIC` (`L14-36`), remove all `.nav-group-title` headings, add `44px` top header + `#sidebar-toggle-btn` + `#portal-sidebar` + `#sidebar-pin-btn` + `#portal-sidebar-backdrop`, add flat clickable `AI 代理連線` + focused `?section=` nav links, bump `?v=18 -> ?v=19` |
| `baoserver/portal/views_pages.py` | `310` | `+40 -> ~350` | Collapse dashboard `#onboarding-details` by default, add `render_agents_body_html`, add `active_section` focused toggle in `render_media_body_html` |
| `baoserver/portal/settings_page.py` | `202` | `+30 -> ~232` | Split `#settings-section-box` vs `#settings-section-ai` (`section=box|ai`), primary MCP Onboarding entry linking `/portal/agents`, collapsed `<details id="legacy-manual-api-details">` around `#panel-llm` + `#byok-card` |
| `baoserver/portal/media_prefs_routes.py` | `285` | `+10 -> ~295` | Parse `section` query param (`playlists`/`discover`/`play-history`/`prefs`) for focused `/portal/media` SSR |
| `baoserver/portal/sessions.py` | `340` | `+25 -> ~365` | Add `reauth_at` window tracking (`stamp_reauth`, `is_reauth_fresh`) on `sessions` |
| `baoserver/portal/auth.py` | `387` | `+20 -> ~407` | Verify user password for step-up reauth & cascade revoke `portal_agents`/`agent_credentials`/`agent_voice_leases` on user disable |
| `baoserver/portal/devices.py` | `443` | `+15 -> ~458` | Cascade revoke `agent_device_bindings`/`agent_credentials`/`agent_voice_leases` inside `unbind_device` |
| `baoserver/portal/pairing.py` | `519` | `+15 -> ~534` | Cascade revoke `agent_device_bindings`/`agent_credentials`/`agent_voice_leases` on device transfer in `claim_device_code` |
| `baoserver/portal/static/settings_ctrl.js` | `355` | `+25 -> ~380` | Bump `?v=19` imports & sync `#settings-section-box` / `#settings-section-ai` cleanly on hashchange |
| `baoserver/portal/static/media_prefs.js` | `109` | `+30 -> ~139` | Add `syncMediaHashSection()` (`#playlists`/`#discover`/`#play-history`/`#prefs`) & wire `onPlaylistMutated` -> `studioCtrl.reloadPlaylists()` |
| `baoserver/portal/static/media_channels.js` | `339` | `+160 -> ~499 (<= 520)` | Fix `BR_20261205` `renderPreview()`: remove collapsed `<details>`, `scrollIntoView`, interactive track rows (`試聽`, `投放音箱`, multi-select + single/batch `POST /api/portal/playlists/{pid}/items`) |
| `baoserver/portal/static/dashboard.js` | `461` | `+5 -> ~466` | Keep `/` focused on bound devices cleanly without full-page onboarding dump |
| `baoserver/portal/static/style.css` | `3` | `3` | Bump `@import` `?v=18 -> ?v=19` |
| `baoserver/portal/http_server.py` | `183` | `+32 -> ~215` | Reject `Authorization` on cookie routes (`L95-105`); SSE stream flush for `GET /portal/mcp` (`L106-125`) |
| `baoserver/portal/web_app.py` | `383` | `+32 -> ~415` | Mount `/portal/agents`, `/api/portal/agents/*`, `/portal/mcp`, `/portal/mcp/skill/onboarding` (`L89, L378-383`) |
| `baoserver/portal/runtime.py` | `309` | `+26 -> ~335` | Wire `agents`, `mcp_server`, `voice_broker` in `PortalRuntime.__init__` (`L43-50`) |
| `baoserver/agent/llm_slot_dispatch.py` | `147` | `+45 -> ~192` | Check `VoiceBridgePort` before `dispatch_slot_cmsgw_relay`/`gcp_vertex` (`L18, L73`); fallback on timeout |
| `baoserver/main.py` | `309` | `+16 -> ~325` | Inject `VoiceBridgeBroker` into agent runtime at composition root |
| `baoserver/portal/static/agents.js` | *(new)* | `<= 550` | Pure-DOM 1->2->3 wizard, one-time reveal closure (`pagehide` wipe), management table |
| `baoserver/portal/static/sidebar_nav.js` | *(new)* | `<= 180` | CMSAI-aligned collapsible sidebar controller (`baoserver.portal.sidebar.v1`, `768px` breakpoint, Pin push/drawer, auto-close, zero `.focus()`, zero `innerHTML`) |
| `baoserver/portal/static/app.js` | `130` | `+25 -> ~155` | Dispatch `initAgentsPage` & `initCollapsibleSidebar` (`?v=19`) & invoke `syncMediaHashSection()` on `hashchange` |
| `baoserver/portal/static/box_playback_deck.js` | `184` | `+26 -> ~210` | Live `voice_agent_bound` status badge |
| `baoserver/portal/static/style_base.css` | `169` | `+120 -> ~289` | Zero-width collapsed sidebar default, `44px` top toggle header, `768px` overlay drawer vs pinned push layout, backdrop, wizard, one-time token card, and voice agent badge styles |
