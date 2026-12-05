"""Multi-tenant Streamable HTTP /portal/mcp server (JSON-RPC 2.0 + SSE keepalive/replay + session teardown) (A2)."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
import secrets
import threading
import time
from typing import Any, Iterator, Mapping

from baoserver.portal.agents import AgentAuthContext
from baoserver.portal.db import PortalAuthError, PortalError, PortalValidationError
from baoserver.portal.mcp_auth import authenticate_mcp_request, is_public_mcp_skill_route
from baoserver.portal.mcp_tools import (
    McpRpcError,
    call_tool,
    list_resources_catalog,
    list_tools_catalog,
    read_resource,
    render_onboarding_skill_markdown,
)
from baoserver.portal.views_shell import MAX_JSON_BODY_BYTES, PortalHttpResponse, _error_response, _get_header, _json_response

_SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
_DEFAULT_PROTOCOL_VERSION = "2025-03-26"
_REPLAY_MAX_EVENTS = 128


@dataclass
class McpSessionState:
    session_id: str
    agent_id: str
    user_id: str
    cred_id: str
    protocol_version: str
    created_monotonic: float
    last_seen_monotonic: float
    initialized: bool = False
    closed: bool = False
    event_seq: int = 0
    replay_buffer: deque[tuple[int, str, str]] = field(default_factory=lambda: deque(maxlen=_REPLAY_MAX_EVENTS))
    cond: threading.Condition = field(default_factory=threading.Condition)


def _rpc_ok(req_id: Any, result: Any, *, session_id: str | None = None) -> PortalHttpResponse:
    hdrs = {"Mcp-Session-Id": session_id} if session_id else None
    return _json_response(200, {"jsonrpc": "2.0", "id": req_id, "result": result}, headers=hdrs)


def _rpc_err(
    req_id: Any,
    rpc_code: int,
    message: str,
    *,
    status: int = 200,
    data: dict[str, Any] | None = None,
    session_id: str | None = None,
) -> PortalHttpResponse:
    err: dict[str, Any] = {"code": int(rpc_code), "message": message}
    if data is not None:
        err["data"] = data
    hdrs = {"Mcp-Session-Id": session_id} if session_id else None
    return _json_response(status, {"jsonrpc": "2.0", "id": req_id, "error": err}, headers=hdrs)


class McpServer:
    """Tenant-isolated Streamable HTTP endpoint handler for /portal/mcp."""

    def __init__(
        self,
        runtime: Any,
        *,
        keepalive_s: float = 20.0,
        session_ttl_s: float = 3600.0,
        max_sessions: int = 256,
        max_keepalive_ticks: int | None = None,
    ) -> None:
        self.runtime = runtime
        self._keepalive_s = max(0.02, float(keepalive_s))
        self._session_ttl_s = max(5.0, float(session_ttl_s))
        self._max_sessions = max(16, int(max_sessions))
        self._max_keepalive_ticks = max_keepalive_ticks
        self._lock = threading.Lock()
        self._sessions: dict[str, McpSessionState] = {}

    def _prune_expired_locked(self, now: float) -> None:
        dead = [
            sid
            for sid, sess in self._sessions.items()
            if sess.closed or (now - sess.last_seen_monotonic) > self._session_ttl_s
        ]
        for sid in dead:
            sess = self._sessions.pop(sid, None)
            if sess is not None:
                with sess.cond:
                    sess.closed = True
                    sess.cond.notify_all()
        while len(self._sessions) >= self._max_sessions:
            oldest_sid = min(self._sessions, key=lambda k: self._sessions[k].last_seen_monotonic)
            oldest = self._sessions.pop(oldest_sid, None)
            if oldest is not None:
                with oldest.cond:
                    oldest.closed = True
                    oldest.cond.notify_all()

    def _create_session(self, agent_ctx: AgentAuthContext, protocol_version: str) -> McpSessionState:
        now = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now)
            sid = secrets.token_urlsafe(24)
            sess = McpSessionState(
                session_id=sid,
                agent_id=agent_ctx.agent_id,
                user_id=agent_ctx.user_id,
                cred_id=agent_ctx.cred_id,
                protocol_version=protocol_version,
                created_monotonic=now,
                last_seen_monotonic=now,
            )
            self._sessions[sid] = sess
            return sess

    def _require_session(self, headers: Mapping[str, str], agent_ctx: AgentAuthContext) -> McpSessionState:
        sid = _get_header(headers, "Mcp-Session-Id").strip()
        if not sid:
            raise PortalValidationError("MCP_SESSION_REQUIRED", "Mcp-Session-Id header is required")
        now = time.monotonic()
        with self._lock:
            self._prune_expired_locked(now)
            sess = self._sessions.get(sid)
            if sess is None or sess.closed:
                raise PortalError("MCP_SESSION_NOT_FOUND", "unknown or terminated MCP session", http_status=404)
            if sess.agent_id != agent_ctx.agent_id or sess.user_id != agent_ctx.user_id:
                raise PortalError("MCP_TENANT_FORBIDDEN", "Mcp-Session-Id belongs to another agent", http_status=403)
            sess.last_seen_monotonic = now
            return sess

    def get_session(self, session_id: str) -> McpSessionState | None:
        with self._lock:
            return self._sessions.get((session_id or "").strip())

    def push_session_event(self, session_id: str, event_name: str, data: Mapping[str, Any]) -> int | None:
        """Append one SSE event to a session's replay buffer and wake active listeners."""
        sess = self.get_session(session_id)
        if sess is None:
            return None
        payload = json.dumps(dict(data), ensure_ascii=False)
        with sess.cond:
            if sess.closed:
                return None
            sess.event_seq += 1
            eid = sess.event_seq
            sess.replay_buffer.append((eid, str(event_name or "message"), payload))
            sess.last_seen_monotonic = time.monotonic()
            sess.cond.notify_all()
            return eid

    emit_session_event = push_session_event

    def push_agent_event(self, agent_id: str, event_name: str, data: Mapping[str, Any]) -> int:
        """Push an SSE notification to all active MCP sessions owned by agent_id."""
        with self._lock:
            targets = [s.session_id for s in self._sessions.values() if s.agent_id == agent_id and not s.closed]
        pushed = 0
        for sid in targets:
            if self.push_session_event(sid, event_name, data) is not None:
                pushed += 1
        return pushed

    def _release_voice_leases(self, session_id: str, agent_id: str) -> None:
        broker = getattr(self.runtime, "voice_broker", None)
        if broker is None:
            return
        for fn_name in ("release_for_session", "release_leases_for_session"):
            fn = getattr(broker, fn_name, None)
            if callable(fn):
                fn(session_id=session_id, agent_id=agent_id)
                return

    def close_session(self, session_id: str, agent_id: str) -> bool:
        with self._lock:
            sess = self._sessions.pop((session_id or "").strip(), None)
        if sess is None:
            return False
        with sess.cond:
            sess.closed = True
            sess.cond.notify_all()
        self._release_voice_leases(sess.session_id, agent_id)
        return True

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for sess in sessions:
            with sess.cond:
                sess.closed = True
                sess.cond.notify_all()
            self._release_voice_leases(sess.session_id, sess.agent_id)

    def handle_http(
        self,
        method: str,
        path: str,
        qparams: dict[str, list[str]],
        raw_query: str,
        headers: Mapping[str, str],
        body: bytes,
        *,
        origin_url: str = "https://baoserver.local",
    ) -> PortalHttpResponse:
        """Handle public /portal/mcp/skill/* or authenticated Streamable HTTP /portal/mcp."""
        m = (method or "GET").upper()
        clean_path = (path or "").strip()
        if is_public_mcp_skill_route(clean_path):
            if m not in ("GET", "HEAD"):
                return _json_response(405, {"ok": False, "error": {"code": "PORTAL_METHOD_NOT_ALLOWED", "message": "method not allowed"}})
            md = render_onboarding_skill_markdown(origin_url)
            return PortalHttpResponse(status=200, body=md.encode("utf-8"), content_type="text/markdown; charset=utf-8", headers={"Cache-Control": "no-store"})

        if clean_path != "/portal/mcp":
            return _json_response(404, {"ok": False, "error": {"code": "PORTAL_NOT_FOUND", "message": "endpoint not found"}})
        if m not in ("GET", "POST", "DELETE"):
            return _json_response(405, {"ok": False, "error": {"code": "PORTAL_METHOD_NOT_ALLOWED", "message": "method not allowed"}})

        try:
            agent_ctx = authenticate_mcp_request(self.runtime.agents, headers, raw_query=raw_query, qparams=qparams)
        except PortalAuthError as exc:
            return _error_response(exc)

        try:
            if m == "POST":
                return self._handle_post(agent_ctx, headers, body, origin_url=origin_url)
            if m == "GET":
                return self._handle_get_sse(agent_ctx, headers)
            return self._handle_delete(agent_ctx, headers)
        except PortalError as exc:
            return _error_response(exc)

    def _handle_post(
        self,
        agent_ctx: AgentAuthContext,
        headers: Mapping[str, str],
        body: bytes,
        *,
        origin_url: str,
    ) -> PortalHttpResponse:
        if len(body) > MAX_JSON_BODY_BYTES:
            return _rpc_err(None, -32600, "request payload too large", status=413)
        try:
            payload = json.loads(body.decode("utf-8") if body else "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _rpc_err(None, -32700, "Parse error: invalid JSON", status=400)
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0" or not isinstance(payload.get("method"), str):
            return _rpc_err(payload.get("id") if isinstance(payload, dict) else None, -32600, "Invalid Request", status=400)

        rpc_method = payload["method"].strip()
        has_id = "id" in payload and payload.get("id") is not None
        req_id = payload.get("id")
        params = payload.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _rpc_err(req_id, -32602, "params must be an object", status=400 if not has_id else 200)

        if rpc_method == "initialize":
            if not has_id:
                return _rpc_err(None, -32600, "initialize must include an id", status=400)
            req_ver = str(params.get("protocolVersion") or "").strip()
            neg_ver = req_ver if req_ver in _SUPPORTED_PROTOCOL_VERSIONS else _DEFAULT_PROTOCOL_VERSION
            sess = self._create_session(agent_ctx, neg_ver)
            return _rpc_ok(
                req_id,
                {
                    "protocolVersion": neg_ver,
                    "capabilities": {"tools": {"listChanged": False}, "resources": {"subscribe": False, "listChanged": False}},
                    "serverInfo": {"name": "baoserver-portal-mcp", "version": "1.0.0"},
                },
                session_id=sess.session_id,
            )

        sess = self._require_session(headers, agent_ctx)
        if not has_id or rpc_method.startswith("notifications/"):
            if rpc_method == "notifications/initialized":
                sess.initialized = True
            return PortalHttpResponse(status=202, body=b"", content_type="application/json; charset=utf-8", headers={"Mcp-Session-Id": sess.session_id, "Cache-Control": "no-store"})

        try:
            if rpc_method == "ping":
                return _rpc_ok(req_id, {}, session_id=sess.session_id)
            if rpc_method == "tools/list":
                return _rpc_ok(req_id, {"tools": list_tools_catalog()}, session_id=sess.session_id)
            if rpc_method == "tools/call":
                tname = str(params.get("name") or "").strip()
                targs = params.get("arguments") or {}
                if not isinstance(targs, dict):
                    raise McpRpcError(-32602, "PORTAL_INVALID_INPUT", "arguments must be an object")
                res_obj = call_tool(self.runtime, agent_ctx, session_id=sess.session_id, name=tname, arguments=targs)
                return _rpc_ok(
                    req_id,
                    {"content": [{"type": "text", "text": json.dumps(res_obj, ensure_ascii=False)}], "structuredContent": res_obj},
                    session_id=sess.session_id,
                )
            if rpc_method == "resources/list":
                return _rpc_ok(req_id, {"resources": list_resources_catalog()}, session_id=sess.session_id)
            if rpc_method == "resources/read":
                res_obj = read_resource(str(params.get("uri") or ""), origin_url=origin_url)
                return _rpc_ok(req_id, res_obj, session_id=sess.session_id)
            return _rpc_err(req_id, -32601, f"Method not found: {rpc_method}", session_id=sess.session_id)
        except McpRpcError as exc:
            return _rpc_err(req_id, exc.rpc_code, exc.message, data=exc.data, session_id=sess.session_id)

    def _handle_get_sse(self, agent_ctx: AgentAuthContext, headers: Mapping[str, str]) -> PortalHttpResponse:
        sess = self._require_session(headers, agent_ctx)
        raw_last = _get_header(headers, "Last-Event-ID").strip()
        try:
            last_id = int(raw_last) if raw_last else -1
        except ValueError:
            last_id = -1

        def _sse_iter() -> Iterator[bytes]:
            cursor = last_id
            keepalive_ticks = 0
            yield b"retry: 5000\n: mcp-stream-open\n\n"
            while True:
                out_chunks: list[bytes] = []
                closed_now = False
                with sess.cond:
                    for eid, ename, payload_json in sess.replay_buffer:
                        if eid > cursor:
                            cursor = eid
                            out_chunks.append(f"id: {eid}\nevent: {ename}\ndata: {payload_json}\n\n".encode("utf-8"))
                    if sess.closed:
                        closed_now = True
                    elif not out_chunks:
                        sess.cond.wait(timeout=self._keepalive_s)
                        for eid, ename, payload_json in sess.replay_buffer:
                            if eid > cursor:
                                cursor = eid
                                out_chunks.append(f"id: {eid}\nevent: {ename}\ndata: {payload_json}\n\n".encode("utf-8"))
                        closed_now = sess.closed
                for chunk in out_chunks:
                    yield chunk
                if closed_now:
                    break
                if self.runtime.agents.reload_auth_context(sess.cred_id) is None:
                    self.close_session(sess.session_id, sess.agent_id)
                    yield b'event: session_revoked\ndata: {"reason":"MCP_AUTH_BEARER_REQUIRED"}\n\n'
                    break
                if not out_chunks:
                    yield b": keepalive\n\n"
                    keepalive_ticks += 1
                    if self._max_keepalive_ticks is not None and keepalive_ticks >= self._max_keepalive_ticks:
                        break

        return PortalHttpResponse(
            status=200,
            body=b"",
            content_type="text/event-stream; charset=utf-8",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Mcp-Session-Id": sess.session_id},
            stream=_sse_iter(),
        )

    def _handle_delete(self, agent_ctx: AgentAuthContext, headers: Mapping[str, str]) -> PortalHttpResponse:
        sess = self._require_session(headers, agent_ctx)
        self.close_session(sess.session_id, agent_ctx.agent_id)
        return _json_response(200, {"ok": True, "session_id": sess.session_id, "closed": True})


__all__ = ["McpServer", "McpSessionState"]
