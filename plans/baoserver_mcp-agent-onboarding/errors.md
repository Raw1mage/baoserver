# Errors: baoserver_mcp-agent-onboarding

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| `agents.AgentStore` | `AgentRecord` / `IssuedToken` | ok | Agent created, rotated, updated, or revoked cleanly | `baoserver/portal/agents.py:AgentStore` |
| `agents.AgentStore` | `PortalAuthError` / `PortalForbiddenError` | failed | Reauth expired (`403`), bad name (`400`), or cross-tenant access (`403`) | `baoserver/portal/agents.py:AgentStore` |
| `agents.AgentStore` | `[]` | empty | User has zero onboarded MCP agents | `baoserver/portal/agents.py:AgentStore.list_agents` |
| `agents.AgentStore` | `not-run` | not-run | Token rotation skipped when agent disabled | `baoserver/portal/agents.py:AgentStore` |
| `agents.AgentStore` | `n/a (transactional SQLite)` | indeterminate | WAL transaction commits or rolls back atomically | `n/a (transactional SQLite)` |
| `mcp_auth.authenticate` | `McpAgentContext` | ok | Valid `Authorization: Bearer bao_...` verified via `hmac.compare_digest` | `baoserver/portal/mcp_auth.py:authenticate_bearer` |
| `mcp_auth.authenticate` | `401 MCP_AUTH_REQUIRED` | failed | Missing Bearer, browser cookie present, `?token=` query, or revoked token | `baoserver/portal/mcp_auth.py:authenticate_bearer` |
| `mcp_auth.authenticate` | `n/a (every /portal/mcp requires auth)` | empty | Public skill `/portal/mcp/skill/*` bypasses `mcp_auth` | `n/a (every /portal/mcp requires auth)` |
| `mcp_auth.authenticate` | `not-run` | not-run | Tokenless public skill route `/portal/mcp/skill/onboarding` | `baoserver/portal/mcp_server.py` |
| `mcp_auth.authenticate` | `n/a (constant-time HMAC)` | indeterminate | HMAC comparison is deterministic | `n/a (constant-time HMAC)` |
| `voice_broker.dispatch_turn` | `VoiceTurnResponse` | ok | External MCP agent replied within `deadline_s` | `baoserver/portal/voice_broker.py:VoiceBridgeBroker` |
| `voice_broker.dispatch_turn` | `None` (fallback trigger) | empty | No active lease, disconnected, or timeout -> fallback to `llm_direct` | `baoserver/portal/voice_broker.py:VoiceBridgeBroker` |
| `voice_broker.dispatch_turn` | `PortalForbiddenError` | failed | Agent attempted `bao_reply_voice_turn` for unbound `devid` or expired turn | `baoserver/portal/voice_broker.py:VoiceBridgeBroker` |
| `voice_broker.dispatch_turn` | `not-run` | not-run | Deterministic Zero-AI rule already handled turn before agent layer | `baoserver/edge/nlu_dispatch.py` |
| `voice_broker.dispatch_turn` | `n/a (bounded future)` | indeterminate | Bounded wait always resolves or times out | `n/a (bounded future)` |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `PORTAL_REAUTH_REQUIRED` | Step-up reauth > 300s old on create/rename/scope/rotate/delete | HTTP `403` | Prompt user for current password in Step 1 / modal |
| `MCP_AUTH_BEARER_REQUIRED` | Cookie or `?token=` sent to `/portal/mcp`, or missing/revoked Bearer | HTTP `401` | Use `Authorization: Bearer bao_<token>` header only |
| `WEB_AUTH_BEARER_FORBIDDEN` | `Authorization: Bearer ...` sent to Web UI cookie route | HTTP `401` | Remove `Authorization` header on browser cookie routes |
| `MCP_SCOPE_FORBIDDEN` | Tool call targets `devid` outside `allowed_devids` or missing scope | JSON-RPC `-32003` | Adjust device binding/scopes in `/portal/agents` |
| `VOICE_LEASE_CONFLICT` | Another agent holds an active voice lease on `devid` | JSON-RPC `-32004` | Release prior lease or pass `force=true` by same owner |
| `VOICE_TURN_EXPIRED` | `bao_reply_voice_turn` arrived after `deadline_s` fallback | JSON-RPC `-32005` | Agent missed deadline; turn already handled by fallback LLM |
