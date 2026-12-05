# Specification: baoserver_mcp-agent-onboarding

## Purpose

Enable `baoserver` users to onboard their own external AI Agents in 3 steps (`1->2->3` wizard -> copy-paste prompt -> Streamable HTTP `/portal/mcp`) to manage bound speakers/playlists/alarms and optionally take over live speaker voice turns behind NAT with strict multi-tenant and Web-vs-MCP auth isolation.

## Requirements

### Requirement: Track A 1->2->3 Onboarding Wizard, SQLite v11 & Cookie+CSRF Issuance
`baoserver/portal/migrations.py` (`apply_v11_migration`) SHALL create `portal_agents`, `agent_credentials`, `agent_device_bindings`, and `agent_voice_leases`. Authenticated browser users (`SessionContext` + CSRF) SHALL be able to create, rename, scope-edit, toggle, rotate, or delete an agent directly without forced password re-entry (`POST /api/portal/agents/reauth` remains available if explicitly invoked). Tokens (`bao_` + 32B urlsafe) SHALL be stored solely as HMAC-SHA256 hashes (`hmac.compare_digest`) and revealed once in Step 3 (`Cache-Control: no-store`, memory-only closure cleared on `pagehide`/close) with Tab 1 ("直接貼給 AI 助理") and Tab 2 ("進階 JSON 設定"). `/portal/agents` SHALL sit as a 1-level flat sidebar leaf (`AI 代理連線`), and legacy manual API/`cURL` forms SHALL be tucked under a collapsible "進階手動設定（傳統 API）" section.

#### Scenario: User creates a device-locked agent and rotates its token
- **WHEN** an authenticated user completes Step 1 (`display_name` 1–40 chars) and Step 2 (selects `devid`, `device_locked=true` default) without re-entering a password
- **THEN** Step 3 immediately reveals `bao_<token>` once in memory, stores only its HMAC-SHA256 hash, and rotating the token atomically invalidates the prior credential.

### Requirement: Track B Multi-Tenant Streamable HTTP MCP Endpoint (`/portal/mcp`)
`baoserver/portal/mcp_server.py` SHALL expose `/portal/mcp` (`POST` JSON-RPC, `GET` SSE with `20s` keepalive & `Last-Event-ID` replay, `DELETE` session) using `Mcp-Session-Id`. `mcp_auth.py` SHALL enforce strict Bearer-only auth (rejecting browser cookies and `?token=` query credentials with `401`), while Web UI cookie routes (`http_server.py`) SHALL reject/strip `Authorization` (`401`). Tokenless skill/guide resources (`/portal/mcp/skill/onboarding`, `baoserver://skill/onboarding`) SHALL use `<YOUR_PORTAL_ISSUED_TOKEN>` placeholders. All MCP tools (`mcp_tools.py`) SHALL enforce `user_id`, `allowed_devids`, and `scopes`.

#### Scenario: Browser cookie sent to `/portal/mcp` is rejected
- **WHEN** a client sends `GET /portal/mcp` or `POST /portal/mcp` with a browser session cookie or `?token=...` instead of `Authorization: Bearer bao_...`
- **THEN** `mcp_auth.py` fails closed with `401 MCP_AUTH_BEARER_REQUIRED`.

### Requirement: Track C Outbound Voice Agent Takeover Bridge & Deterministic Fallback
`baoserver/core/voice_bridge.py` SHALL define a narrow `VoiceBridgePort` Protocol (zero upward imports) implemented by `baoserver/portal/voice_broker.py` and injected via `main.py`. When an external MCP agent holds an active `agent_voice_leases` lease for `devid`, `agent/llm_slot_dispatch.py` SHALL dispatch the turn to `VoiceBridgePort` (waking SSE / `bao_wait_voice_turn(timeout_seconds=55)` and accepting `bao_reply_voice_turn(turn_id, text, play_url?, action?)`). If the external agent disconnects or times out before `deadline_ms`, `llm_slot_dispatch.py` SHALL fall back deterministically to the device's configured `llm_direct`/`cmsai_hook` (or spoken notice). Device Deck (`box_playback_deck.js`) SHALL show live `voice_agent_bound` status.

#### Scenario: External MCP agent disconnects mid-turn
- **WHEN** a speaker bound to an external MCP voice lease sends a voice turn and the MCP agent fails to reply before timeout or disconnects
- **THEN** `VoiceBridgeBroker` marks the lease disconnected/expired and `llm_slot_dispatch.py` falls back cleanly to `llm_direct` / `cmsai_hook` without dropping the speaker turn.

## Acceptance Checks

- `plan-validate.ts plans/baoserver_mcp-agent-onboarding --target-state planned --placeholders block` exits `0` with zero blockers.
- `specbase_diagram_validate` passes for both `idef0.json` and `grafcet.json`.
- `git status --short` shows zero edits to `baoserver/`.
