"""Strict Bearer-only MCP auth & Web-vs-MCP auth boundary isolation helpers (A2, A4)."""
from __future__ import annotations

from typing import Mapping, Sequence
import urllib.parse

from baoserver.portal.agents import AgentAuthContext, AgentStore
from baoserver.portal.db import PortalAuthError
from baoserver.portal.views_shell import _get_header

_FORBIDDEN_QUERY_TOKEN_KEYS = frozenset({"token", "access_token", "bao_token", "auth", "api_key"})


def is_mcp_route(path: str) -> bool:
    """Return True when request path belongs to /portal/mcp namespace."""
    clean = (path or "").strip()
    return clean == "/portal/mcp" or clean.startswith("/portal/mcp/")


def is_public_mcp_skill_route(path: str) -> bool:
    """Return True for unauthenticated tokenless skill endpoints under /portal/mcp/skill/*."""
    clean = (path or "").strip()
    return clean in ("/portal/mcp/skill/onboarding", "/portal/mcp/skill/onboarding.md")


def reject_bearer_on_web_route(path: str, headers: Mapping[str, str]) -> None:
    """Reject Authorization headers (e.g., Bearer tokens) on non-MCP Web UI/API cookie routes."""
    if is_mcp_route(path):
        return
    if _get_header(headers, "Authorization").strip():
        raise PortalAuthError(
            "WEB_AUTH_BEARER_FORBIDDEN",
            "Authorization header is forbidden on Portal Web UI/API cookie routes",
        )


def _extract_bearer_token(auth_header: str) -> str:
    raw = (auth_header or "").strip()
    if not raw:
        return ""
    scheme, sep, token = raw.partition(" ")
    if not sep or scheme.lower() != "bearer":
        return ""
    clean = token.strip()
    if not clean or any(ch.isspace() for ch in clean):
        return ""
    return clean


def _has_forbidden_query_token(
    raw_query: str = "",
    qparams: Mapping[str, Sequence[str]] | None = None,
) -> bool:
    if qparams:
        for k in qparams:
            if str(k or "").strip().lower() in _FORBIDDEN_QUERY_TOKEN_KEYS:
                return True
    if raw_query:
        parsed = urllib.parse.parse_qs(raw_query, keep_blank_values=True)
        for k in parsed:
            if str(k or "").strip().lower() in _FORBIDDEN_QUERY_TOKEN_KEYS:
                return True
    return False


def authenticate_mcp_request(
    agent_store: AgentStore,
    headers: Mapping[str, str],
    *,
    raw_query: str = "",
    qparams: Mapping[str, Sequence[str]] | None = None,
) -> AgentAuthContext:
    """Authenticate /portal/mcp strictly via Authorization: Bearer bao_...; reject cookies/?token=."""
    if _get_header(headers, "Cookie").strip():
        raise PortalAuthError(
            "MCP_AUTH_BEARER_REQUIRED",
            "browser Cookie headers are forbidden on /portal/mcp; send Authorization: Bearer token only",
        )
    if _has_forbidden_query_token(raw_query=raw_query, qparams=qparams):
        raise PortalAuthError(
            "MCP_AUTH_BEARER_REQUIRED",
            "URL query token parameters are forbidden on /portal/mcp; send Authorization: Bearer header only",
        )
    raw_token = _extract_bearer_token(_get_header(headers, "Authorization"))
    if not raw_token:
        raise PortalAuthError(
            "MCP_AUTH_BEARER_REQUIRED",
            "missing or malformed Authorization: Bearer token for /portal/mcp",
        )
    ctx = agent_store.verify_token(raw_token)
    if ctx is None:
        raise PortalAuthError(
            "MCP_AUTH_BEARER_REQUIRED",
            "invalid, disabled, or revoked MCP bearer token",
        )
    return ctx


__all__ = [
    "authenticate_mcp_request",
    "is_mcp_route",
    "is_public_mcp_skill_route",
    "reject_bearer_on_web_route",
]
