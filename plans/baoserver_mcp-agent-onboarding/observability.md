# Observability: baoserver_mcp-agent-onboarding

## Events

| Event Kind | Track | Fields (Zero-Secret) | Purpose |
| ---------- | ----- | -------------------- | ------- |
| `portal.agent.created` | A | `user_id`, `agent_id`, `token_prefix`, `devids`, `device_locked` | Audit onboarding (never log raw `bao_` token) |
| `portal.agent.rotated` | A | `user_id`, `agent_id`, `old_prefix`, `new_prefix` | Audit atomic token rotation |
| `portal.agent.revoked` | A | `user_id`, `agent_id`, `reason` | Audit disable/delete/device-transfer cascade |
| `portal.mcp.session` | B | `agent_id`, `session_id`, `transport`, `state` | Track Streamable HTTP `Mcp-Session-Id` & SSE lifecycle |
| `portal.mcp.auth_rejected` | B | `reason`, `path` | Detect cookie/`?token=` leaks or Web-vs-MCP boundary violations |
| `voice.bridge.turn` | C | `devid`, `agent_id`, `outcome`, `latency_ms` | Track `mcp_replied` vs `fallback_llm` vs `timeout` |

## Metrics

- `baoserver_mcp_sessions_active`: Gauge of open `/portal/mcp` sessions.
- `baoserver_mcp_tool_calls_total{tool,outcome}`: Counter of scoped MCP tool invocations.
- `baoserver_voice_bridge_turns_total{outcome}`: Counter (`mcp_replied`, `fallback_timeout`, `fallback_no_lease`).
- `baoserver_auth_boundary_rejections_total{surface,reason}`: Counter of Web-vs-MCP auth isolation blocks.
