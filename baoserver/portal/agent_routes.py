"""Portal SSR page & REST API handlers for /portal/agents & /api/portal/agents/* (A1)."""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.agents import ALLOWED_AGENT_SCOPES
from baoserver.portal.db import PortalValidationError
from baoserver.portal.sessions import SessionContext
from baoserver.portal.views_shell import _esc

_AGENT_ITEM_RX = re.compile(r"^/api/portal/agents/([^/]+)$")
_AGENT_ROTATE_RX = re.compile(r"^/api/portal/agents/([^/]+)/rotate$")
_ALLOWED_PATCH_KEYS = frozenset({"display_name", "status", "devids", "device_locked", "scopes", "password"})


def _resolve_origin_url(router: Any, headers: Mapping[str, str]) -> str:
    pub = str(getattr(getattr(router.runtime.cfg, "portal", None), "public_origin", "") or "").strip().rstrip("/")
    if pub.startswith(("https://", "http://")):
        return pub
    host = ""
    proto = "https"
    for k, v in headers.items():
        lk = k.lower()
        if lk == "host":
            host = str(v or "").strip()
        elif lk == "x-forwarded-proto":
            cand = str(v or "").strip().lower()
            if cand in ("http", "https"):
                proto = cand
    if not host or any(ch in host for ch in ("\r", "\n", " ", "/", "@")):
        return "https://baoserver.local"
    return f"{proto}://{host}"


def _build_onboarding_bundle(
    origin_url: str,
    agent: dict[str, Any],
    raw_token: str,
) -> tuple[str, dict[str, Any]]:
    mcp_url = f"{origin_url}/portal/mcp"
    skill_url = f"{origin_url}/portal/mcp/skill/onboarding"
    mcp_config = {
        "mcpServers": {
            "baoserver": {
                "type": "http",
                "url": mcp_url,
                "headers": {"Authorization": f"Bearer {raw_token}"},
            }
        }
    }
    bindings = agent.get("bindings") or []
    dev_lines = [
        f"- {b['nickname']} ({b['devid']})" if b.get("nickname") else f"- {b['devid']}"
        for b in bindings
    ]
    dev_summary = "\n".join(dev_lines) if dev_lines else "- （尚未指定裝置，請於網頁設定授權）"
    scopes = ", ".join(agent.get("scopes") or ALLOWED_AGENT_SCOPES)
    prompt_text = (
        f"請幫我連接我的「小豹音箱（baoserver）」MCP 服務：\n"
        f"1. 連線名稱：{agent['display_name']}\n"
        f"2. MCP Server URL（Streamable HTTP）：{mcp_url}\n"
        f"3. Authorization Header：Bearer {raw_token}\n"
        f"4. 授權範圍（{scopes}）裝置：\n{dev_summary}\n"
        f"5. 請先讀取操作指引（無憑證公開指南）：{skill_url} 或 MCP Resource `baoserver://skill/onboarding`，"
        f"完成連線測試後告訴我目前音箱狀態與可用功能。"
    )
    return prompt_text, mcp_config


def render_agents_body_html(*, reauth_fresh: bool = False) -> str:
    """Render pure-DOM mount containers for /portal/agents 1->2->3 onboarding wizard & table."""
    reauth_attr = "true" if reauth_fresh else "false"
    return (
        f'<main class="container" data-reauth-fresh="{_esc(reauth_attr)}">'
        '<div class="card-head"><div><h1>AI 代理連線（MCP Onboarding）</h1>'
        '<p class="muted">透過 1→2→3 精靈產生一次性權杖，貼給 OpenCode／Claude Code／Cursor 即可遠端控制音箱、管理播放清單或接管語音對話。</p>'
        "</div></div>"
        '<div id="agents-status" class="status-banner hidden" role="status" aria-live="polite"></div>'
        '<section id="agents-wizard-mount" class="card"></section>'
        '<div id="agents-reveal-mount" class="hidden" hidden></div>'
        '<section class="card">'
        '<div class="card-head"><h2>已連線的 AI 代理</h2>'
        '<button type="button" id="agents-refresh-btn" class="btn btn-sm">重新整理</button></div>'
        '<div id="agents-list-mount"></div>'
        "</section></main>"
    )


def handle_agents_page(
    router: Any,
    ctx: SessionContext,
    *,
    render_shell_fn: Callable[..., str],
    html_resp_fn: Callable[..., Any],
) -> Any:
    """Render authenticated user's /portal/agents SSR page."""
    reauth_fresh = router.runtime.sessions.reauth_remaining_s(ctx) > 0
    return html_resp_fn(
        200,
        render_shell_fn(
            title="AI 代理連線 · 小豹音箱管理",
            page="agents",
            body_html=render_agents_body_html(reauth_fresh=reauth_fresh),
            csrf_token=ctx.csrf_token,
            username=ctx.username,
            active_nav="agents",
            role=ctx.role,
            ytlite_entitled=ctx.ytlite_entitled,
        ),
    )


def handle_agents_api(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    body: bytes,
    headers: Mapping[str, str],
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[..., Any],
) -> Any | None:
    """Handle /api/portal/agents* REST endpoints cleanly, returning None when path misses."""
    if not (path == "/api/portal/agents" or path.startswith("/api/portal/agents/")):
        return None

    store = router.runtime.agents
    origin_url = _resolve_origin_url(router, headers)

    if path == "/api/portal/agents/reauth" and method == "POST":
        payload = parse_json_fn(body, headers, required=True)
        ttl_s = store.verify_step_up_password(ctx, str(payload.get("password") or ""))
        return json_resp_fn(200, {"ok": True, "reauth_fresh": True, "reauth_ttl_s": ttl_s})

    if path == "/api/portal/agents":
        if method == "GET":
            reauth_ttl_s = router.runtime.sessions.reauth_remaining_s(ctx)
            devices = [
                {
                    "devid": d.devid,
                    "nickname": d.nickname,
                    "online": bool(d.companion_online),
                }
                for d in router.runtime.telemetry.list_devices_dashboard(user_id=ctx.user_id)
            ]
            return json_resp_fn(
                200,
                {
                    "ok": True,
                    "agents": store.list_agents(ctx.user_id),
                    "reauth_fresh": reauth_ttl_s > 0,
                    "reauth_ttl_s": reauth_ttl_s,
                    "devices": devices,
                    "allowed_scopes": list(ALLOWED_AGENT_SCOPES),
                    "mcp_url": f"{origin_url}/portal/mcp",
                    "skill_url": f"{origin_url}/portal/mcp/skill/onboarding",
                },
            )
        if method == "POST":
            payload = parse_json_fn(body, headers, required=True)
            store.require_reauth(ctx, password=payload.get("password"))
            issued = store.create_agent(
                ctx.user_id,
                display_name=payload.get("display_name"),
                devids=payload.get("devids"),
                device_locked=payload.get("device_locked", True),
                scopes=payload.get("scopes"),
            )
            prompt_text, mcp_config = _build_onboarding_bundle(origin_url, issued.agent, issued.token)
            return json_resp_fn(
                201,
                {
                    "ok": True,
                    "agent": issued.agent,
                    "token": issued.token,
                    "token_prefix": issued.token_prefix,
                    "prompt_text": prompt_text,
                    "mcp_config": mcp_config,
                    "mcp_config_json": json.dumps(mcp_config, indent=2, ensure_ascii=False),
                },
                headers={"Cache-Control": "no-store"},
            )

    if (m_rot := _AGENT_ROTATE_RX.match(path)) and method == "POST":
        agent_id = urllib.parse.unquote(m_rot.group(1))
        payload = parse_json_fn(body, headers, required=False)
        store.require_reauth(ctx, password=payload.get("password"))
        issued = store.rotate_token(ctx.user_id, agent_id)
        prompt_text, mcp_config = _build_onboarding_bundle(origin_url, issued.agent, issued.token)
        return json_resp_fn(
            200,
            {
                "ok": True,
                "agent": issued.agent,
                "token": issued.token,
                "token_prefix": issued.token_prefix,
                "prompt_text": prompt_text,
                "mcp_config": mcp_config,
                "mcp_config_json": json.dumps(mcp_config, indent=2, ensure_ascii=False),
            },
            headers={"Cache-Control": "no-store"},
        )

    if m_item := _AGENT_ITEM_RX.match(path):
        agent_id = urllib.parse.unquote(m_item.group(1))
        if method == "GET":
            return json_resp_fn(200, {"ok": True, "agent": store.get_agent(ctx.user_id, agent_id)})
        if method in ("PATCH", "PUT"):
            payload = parse_json_fn(body, headers, required=True)
            unknown = [k for k in payload if k not in _ALLOWED_PATCH_KEYS]
            if unknown:
                raise PortalValidationError("PORTAL_INVALID_INPUT", f"unsupported fields: {', '.join(unknown)}")
            store.require_reauth(ctx, password=payload.get("password"))
            updated = store.update_agent(
                ctx.user_id,
                agent_id,
                display_name=payload.get("display_name"),
                status=payload.get("status"),
                devids=payload.get("devids") if "devids" in payload else None,
                device_locked=payload.get("device_locked") if "device_locked" in payload else None,
                scopes=payload.get("scopes") if "scopes" in payload else None,
            )
            return json_resp_fn(200, {"ok": True, "agent": updated})
        if method == "DELETE":
            payload = parse_json_fn(body, headers, required=False)
            store.require_reauth(ctx, password=payload.get("password"))
            store.delete_agent(ctx.user_id, agent_id)
            return json_resp_fn(200, {"ok": True, "deleted": True, "agent_id": agent_id})

    return None


__all__ = ["handle_agents_api", "handle_agents_page", "render_agents_body_html"]
