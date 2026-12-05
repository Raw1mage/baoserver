"""Multi-tenant voice takeover lease broker, SSE/long-poll wakeup, and deadline fallback (A3)."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import timedelta
import threading
import time
from typing import Any, Callable
import uuid

from baoserver.core.voice_bridge import VoiceTurnRequest, VoiceTurnResponse
from baoserver.portal.agents import AgentAuthContext
from baoserver.portal.db import PortalDatabase, PortalError, PortalForbiddenError, PortalValidationError, utc_now, utc_now_iso

_DEFAULT_LEASE_TTL_S, _DEFAULT_DISPATCH_CAP_S, _MAX_EXPIRED_HISTORY = 120.0, 8.0, 256


@dataclass
class _PendingTurn:
    turn_id: str
    devid: str
    agent_id: str
    user_id: str
    session_id: str
    request_payload: dict[str, Any]
    deadline_monotonic: float
    status: str = "pending"
    response: VoiceTurnResponse | None = None


class VoiceBridgeBroker:
    """Portal-layer implementation of VoiceBridgePort managing exclusive devid voice leases."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        mcp_server: Any = None,
        lease_ttl_s: float = _DEFAULT_LEASE_TTL_S,
        dispatch_cap_s: float = _DEFAULT_DISPATCH_CAP_S,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db, self._mcp_server = db, mcp_server
        self._lease_ttl_s = max(15.0, float(lease_ttl_s))
        self._dispatch_cap_s = max(0.1, float(dispatch_cap_s))
        self._log_fn = log_fn
        self._cond = threading.Condition()
        self._pending_by_turn: dict[str, _PendingTurn] = {}
        self._agent_queues: dict[str, deque[str]] = {}
        self._expired_turns: deque[str] = deque(maxlen=_MAX_EXPIRED_HISTORY)
        self._expired_set: set[str] = set()

    def set_mcp_server(self, mcp_server: Any) -> None:
        self._mcp_server = mcp_server

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
            except Exception:
                pass

    def _mark_expired_id_locked(self, turn_id: str) -> None:
        if turn_id in self._expired_set:
            return
        if len(self._expired_turns) >= _MAX_EXPIRED_HISTORY:
            self._expired_set.discard(self._expired_turns.popleft())
        self._expired_turns.append(turn_id)
        self._expired_set.add(turn_id)

    def _prune_expired_leases(self, now_iso: str | None = None) -> None:
        self.db.execute("DELETE FROM agent_voice_leases WHERE expires_at <= ? OR status != 'active'", (now_iso or utc_now_iso(),))

    def _cancel_turns_locked(self, *, devid: str | None = None, session_id: str | None = None) -> None:
        changed = False
        for t in self._pending_by_turn.values():
            if t.status == "pending" and (not devid or t.devid == devid) and (not session_id or t.session_id == session_id):
                t.status, changed = "cancelled", True
        if changed:
            self._cond.notify_all()

    def acquire_lease(self, *, agent_ctx: AgentAuthContext, devid: str, session_id: str, force: bool = False) -> dict[str, Any]:
        clean_dev, clean_sid = (devid or "").strip(), (session_id or "").strip()
        if not clean_dev or not clean_sid:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "devid and session_id are required")
        now_dt = utc_now()
        now_s, exp_s = utc_now_iso(now_dt), utc_now_iso(now_dt + timedelta(seconds=self._lease_ttl_s))
        with self.db.transaction():
            self._prune_expired_leases(now_s)
            self.db.assert_device_owner(clean_dev, agent_ctx.user_id)
            cur = self.db.fetchone("SELECT agent_id, user_id FROM agent_voice_leases WHERE devid = ?", (clean_dev,))
            if cur is not None:
                if str(cur["user_id"]) != agent_ctx.user_id:
                    raise PortalForbiddenError("MCP_SCOPE_FORBIDDEN", "device belongs to another user")
                if str(cur["agent_id"]) != agent_ctx.agent_id and not force:
                    raise PortalError("VOICE_LEASE_CONFLICT", f"another agent already holds an active voice lease on devid {clean_dev}", http_status=409)
            self.db.execute(
                """
                INSERT INTO agent_voice_leases (devid, agent_id, user_id, session_id, status, last_heartbeat_at, expires_at)
                VALUES (?, ?, ?, ?, 'active', ?, ?)
                ON CONFLICT(devid) DO UPDATE SET
                    agent_id = excluded.agent_id, user_id = excluded.user_id, session_id = excluded.session_id,
                    status = 'active', last_heartbeat_at = excluded.last_heartbeat_at, expires_at = excluded.expires_at
                """,
                (clean_dev, agent_ctx.agent_id, agent_ctx.user_id, clean_sid, now_s, exp_s),
            )
        with self._cond:
            self._cancel_turns_locked(devid=clean_dev)
        self._emit({"kind": "portal.voice_broker.lease_acquired", "devid": clean_dev, "agent_id": agent_ctx.agent_id, "force": bool(force)})
        return {"leased": True, "devid": clean_dev, "agent_id": agent_ctx.agent_id, "session_id": clean_sid, "expires_at": exp_s}

    def release_lease(self, *, agent_ctx: AgentAuthContext, devid: str, session_id: str | None = None) -> dict[str, Any]:
        if not (clean_dev := (devid or "").strip()):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "devid is required")
        with self.db.transaction():
            cnt = self.db.execute("DELETE FROM agent_voice_leases WHERE devid = ? AND agent_id = ? AND user_id = ?", (clean_dev, agent_ctx.agent_id, agent_ctx.user_id))
        if cnt:
            with self._cond:
                self._cancel_turns_locked(devid=clean_dev, session_id=session_id)
            self._emit({"kind": "portal.voice_broker.lease_released", "devid": clean_dev, "agent_id": agent_ctx.agent_id})
        return {"released": bool(cnt > 0), "devid": clean_dev}

    def release_for_session(self, *, session_id: str, agent_id: str | None = None) -> int:
        if not (clean_sid := (session_id or "").strip()):
            return 0
        with self.db.transaction():
            if agent_id:
                cnt = self.db.execute("DELETE FROM agent_voice_leases WHERE session_id = ? AND agent_id = ?", (clean_sid, agent_id.strip()))
            else:
                cnt = self.db.execute("DELETE FROM agent_voice_leases WHERE session_id = ?", (clean_sid,))
        with self._cond:
            self._cancel_turns_locked(session_id=clean_sid)
        if cnt:
            self._emit({"kind": "portal.voice_broker.session_released", "session_id": clean_sid, "count": int(cnt)})
        return int(cnt or 0)

    def get_active_lease(self, devid: str) -> dict[str, Any] | None:
        if not (clean_dev := (devid or "").strip()):
            return None
        now_s = utc_now_iso()
        self._prune_expired_leases(now_s)
        row = self.db.fetchone(
            """
            SELECT l.devid, l.agent_id, l.user_id, l.session_id, l.last_heartbeat_at, l.expires_at,
                   a.display_name, a.status AS agent_status, u.disabled_at
            FROM agent_voice_leases l
            JOIN portal_agents a ON a.agent_id = l.agent_id
            JOIN users u ON u.user_id = l.user_id
            JOIN devices d ON d.devid = l.devid
            WHERE l.devid = ? AND l.status = 'active' AND l.expires_at > ? AND d.owner_user_id = l.user_id
            """,
            (clean_dev, now_s),
        )
        if row is None or row.get("agent_status") != "active" or row.get("disabled_at") is not None:
            return None
        return {
            "devid": str(row["devid"]), "agent_id": str(row["agent_id"]), "user_id": str(row["user_id"]),
            "session_id": str(row["session_id"]), "display_name": str(row["display_name"]),
            "last_heartbeat_at": str(row["last_heartbeat_at"]), "expires_at": str(row["expires_at"]),
        }

    def has_active_lease(self, devid: str) -> bool:
        return self.get_active_lease(devid) is not None

    def dispatch_turn(self, request: VoiceTurnRequest, *, timeout_s: float = _DEFAULT_DISPATCH_CAP_S) -> VoiceTurnResponse | None:
        """Send an outbound voice turn to the leased agent session and await reply up to deadline."""
        lease = self.get_active_lease(request.devid)
        if lease is None or (request.user_id and lease["user_id"] != request.user_id):
            return None
        eff_timeout = max(0.05, min(float(timeout_s), float(request.deadline_s or self._dispatch_cap_s), self._dispatch_cap_s))
        tid = (request.turn_id or "").strip() or f"vt-{uuid.uuid4().hex[:16]}"
        deadline_mono = time.monotonic() + eff_timeout
        payload = {
            "turn_id": tid, "devid": request.devid, "session_id": request.session_id,
            "transcript": request.transcript, "history": list(request.history or []),
            "locale": request.locale, "deadline_s": round(eff_timeout, 3),
        }
        pt = _PendingTurn(
            turn_id=tid, devid=request.devid, agent_id=lease["agent_id"], user_id=lease["user_id"],
            session_id=lease["session_id"], request_payload=payload, deadline_monotonic=deadline_mono,
        )
        with self._cond:
            self._pending_by_turn[tid] = pt
            self._agent_queues.setdefault(pt.agent_id, deque()).append(tid)
            self._cond.notify_all()
        if self._mcp_server is not None:
            emit_fn = getattr(self._mcp_server, "emit_session_event", None) or getattr(self._mcp_server, "push_session_event", None)
            if callable(emit_fn):
                emit_fn(lease["session_id"], "voice_turn", payload)
        with self._cond:
            while pt.status == "pending" and (rem := deadline_mono - time.monotonic()) > 0:
                self._cond.wait(timeout=rem)
            self._pending_by_turn.pop(tid, None)
            if pt.status == "replied" and pt.response is not None:
                return pt.response
            pt.status = "expired"
            self._mark_expired_id_locked(tid)
            return None

    def _pop_next_turn_locked(self, agent_id: str, devid: str | None) -> _PendingTurn | None:
        if not (q := self._agent_queues.get(agent_id)):
            return None
        now_m, kept, found = time.monotonic(), deque(), None
        while q:
            tid = q.popleft()
            pt = self._pending_by_turn.get(tid)
            if pt is None or pt.status != "pending" or pt.deadline_monotonic <= now_m:
                continue
            if found is None and (not devid or pt.devid == devid):
                found = pt
            else:
                kept.append(tid)
        if kept:
            self._agent_queues[agent_id] = kept
        else:
            self._agent_queues.pop(agent_id, None)
        return found

    def _refresh_lease_heartbeat(self, *, agent_id: str, session_id: str, devid: str | None) -> int:
        now_dt = utc_now()
        now_s, exp_s = utc_now_iso(now_dt), utc_now_iso(now_dt + timedelta(seconds=self._lease_ttl_s))
        with self.db.transaction():
            self._prune_expired_leases(now_s)
            if devid:
                return self.db.execute(
                    "UPDATE agent_voice_leases SET last_heartbeat_at = ?, expires_at = ? WHERE devid = ? AND agent_id = ? AND status = 'active'",
                    (now_s, exp_s, devid, agent_id),
                )
            return self.db.execute(
                "UPDATE agent_voice_leases SET last_heartbeat_at = ?, expires_at = ? WHERE agent_id = ? AND session_id = ? AND status = 'active'",
                (now_s, exp_s, agent_id, session_id),
            )

    def wait_turn(
        self,
        *,
        agent_ctx: AgentAuthContext,
        session_id: str,
        devid: str | None = None,
        timeout_seconds: int = 55,
        auth_check_fn: Callable[[], AgentAuthContext | None] | None = None,
    ) -> dict[str, Any]:
        """Block cleanly in short slices up to timeout_seconds, re-validating live auth & leases on every wake."""
        clean_dev = (devid or "").strip() or None
        if not self._refresh_lease_heartbeat(agent_id=agent_ctx.agent_id, session_id=session_id, devid=clean_dev):
            raise PortalForbiddenError("MCP_SCOPE_FORBIDDEN", "agent does not hold an active voice lease")
        deadline_m = time.monotonic() + max(1, min(55, int(timeout_seconds)))
        while True:
            with self._cond:
                if (pt := self._pop_next_turn_locked(agent_ctx.agent_id, clean_dev)) is not None:
                    return {"status": "turn", "turn": dict(pt.request_payload)}
                if (rem := deadline_m - time.monotonic()) <= 0:
                    return {"status": "timeout", "turn": None}
                self._cond.wait(timeout=min(0.25, rem))
            if auth_check_fn is not None and auth_check_fn() is None:
                self.release_for_session(session_id=session_id, agent_id=agent_ctx.agent_id)
                return {"status": "revoked", "turn": None}
            if not self._refresh_lease_heartbeat(agent_id=agent_ctx.agent_id, session_id=session_id, devid=clean_dev):
                return {"status": "lease_ended", "turn": None}

    def reply_turn(
        self,
        *,
        agent_ctx: AgentAuthContext,
        turn_id: str,
        text: str,
        play_url: str | None = None,
        action: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resolve a pending voice turn or raise VOICE_TURN_EXPIRED (-32005) if past deadline."""
        clean_tid, clean_txt = (turn_id or "").strip(), " ".join(str(text or "").strip().split())
        if not clean_tid or not clean_txt:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "turn_id and text are required")
        if action is not None and not isinstance(action, dict):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "action must be an object")
        with self._cond:
            if clean_tid in self._expired_set or (pt := self._pending_by_turn.get(clean_tid)) is None:
                raise PortalError("VOICE_TURN_EXPIRED", "voice turn already expired or unknown", http_status=409)
            if pt.agent_id != agent_ctx.agent_id or pt.user_id != agent_ctx.user_id:
                raise PortalForbiddenError("MCP_SCOPE_FORBIDDEN", "turn_id belongs to another agent")
            if pt.status != "pending" or time.monotonic() > pt.deadline_monotonic:
                pt.status = "expired"
                self._mark_expired_id_locked(clean_tid)
                self._cond.notify_all()
                raise PortalError("VOICE_TURN_EXPIRED", "voice turn exceeded response deadline", http_status=409)
            pt.response = VoiceTurnResponse(
                turn_id=clean_tid, speak_text=clean_txt,
                play_url=str(play_url).strip() if isinstance(play_url, str) and play_url.strip() else None,
                action=dict(action) if action else None,
            )
            pt.status, devid = "replied", pt.devid
            self._cond.notify_all()
        return {"ok": True, "turn_id": clean_tid, "devid": devid, "delivered": True}


__all__ = ["VoiceBridgeBroker"]
