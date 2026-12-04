"""Privacy-aware tenant-scoped conversation history store (A4)."""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Callable
import uuid

from baoserver.portal.db import (
    PortalDatabase,
    PortalError,
    utc_now_iso,
)


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True)
class TurnHistoryRow:
    turn_id: str
    user_id: str
    devid: str
    sid: str
    transcript: str
    reply_text: str
    domain: str
    intent: str
    tool_calls: list[Any]
    stt_ms: int
    llm_ms: int
    tts_ms: int
    total_ms: int
    created_at: str
    owner_user_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        eff_owner = self.owner_user_id or self.user_id
        return {
            "turn_id": self.turn_id,
            "user_id": self.user_id,
            "owner_user_id": eff_owner,
            "devid": self.devid,
            "sid": self.sid,
            "transcript": self.transcript,
            "reply_text": self.reply_text,
            "domain": self.domain,
            "intent": self.intent,
            "tool_calls": list(self.tool_calls),
            "stt_ms": self.stt_ms,
            "llm_ms": self.llm_ms,
            "tts_ms": self.tts_ms,
            "total_ms": self.total_ms,
            "created_at": self.created_at,
        }


def _row_to_history(row: dict[str, Any]) -> TurnHistoryRow:
    raw_tools = row.get("tool_calls_json") or "[]"
    try:
        parsed_tools = json.loads(raw_tools)
        if not isinstance(parsed_tools, list):
            parsed_tools = []
    except Exception:
        parsed_tools = []
    eff_owner = str(row.get("owner_user_id") or row["user_id"] or "")
    return TurnHistoryRow(
        turn_id=row["turn_id"],
        user_id=row["user_id"],
        devid=row["devid"],
        sid=row.get("sid") or "",
        transcript=row["transcript"],
        reply_text=row["reply_text"],
        domain=row.get("domain") or "",
        intent=row.get("intent") or "",
        tool_calls=parsed_tools,
        stt_ms=int(row.get("stt_ms") or 0),
        llm_ms=int(row.get("llm_ms") or 0),
        tts_ms=int(row.get("tts_ms") or 0),
        total_ms=int(row.get("total_ms") or 0),
        created_at=row["created_at"],
        owner_user_id=eff_owner,
    )


class HistoryStore:
    """Persistent SQLite WAL conversation history respecting per-device save_history opt-out."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self._log_fn = log_fn

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
            except Exception:
                pass

    def _assert_owner(self, *, user_id: str, devid: str, route: str) -> None:
        try:
            self.db.assert_device_owner(devid, user_id)
        except PortalError as exc:
            if exc.code == "PORTAL_TENANT_FORBIDDEN":
                self._emit(
                    {
                        "kind": "portal.security.idor_blocked",
                        "user_id": user_id,
                        "target_devid": devid,
                        "route": route,
                    }
                )
            raise

    def record_turn(
        self,
        *,
        turn_id: str | None,
        user_id: str | None,
        devid: str,
        sid: str = "",
        transcript: str = "",
        reply_text: str = "",
        domain: str = "",
        intent: str = "",
        tool_calls: list[Any] | None = None,
        stt_ms: int = 0,
        llm_ms: int = 0,
        tts_ms: int = 0,
        total_ms: int = 0,
        save_history: bool = True,
        created_at: str | None = None,
        owner_user_id: str | None = None,
    ) -> str:
        """Persist turn if save_history=True and owner is bound; skip text write otherwise."""
        tid = (turn_id or "").strip() or str(uuid.uuid4())
        eff_owner = (owner_user_id or user_id or "").strip()
        if not save_history or not eff_owner:
            self._emit(
                {
                    "kind": "portal.history.opt_out_skipped",
                    "devid": devid,
                    "turn_id": tid,
                    "stt_ms": int(stt_ms),
                    "llm_ms": int(llm_ms),
                    "tts_ms": int(tts_ms),
                    "total_ms": int(total_ms),
                }
            )
            return "opt_out_skipped"

        now = created_at or utc_now_iso()
        tools_json = json.dumps(list(tool_calls or []), ensure_ascii=False)
        eff_uid = (user_id or eff_owner).strip()
        with self.db.transaction():
            self.db.execute(
                """
                INSERT OR REPLACE INTO turn_history (
                    turn_id, user_id, owner_user_id, devid, sid, transcript, reply_text,
                    domain, intent, tool_calls_json, stt_ms, llm_ms, tts_ms, total_ms, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    eff_uid,
                    eff_owner,
                    devid,
                    (sid or "")[:128],
                    str(transcript or ""),
                    str(reply_text or ""),
                    str(domain or "")[:64],
                    str(intent or "")[:64],
                    tools_json,
                    max(0, int(stt_ms)),
                    max(0, int(llm_ms)),
                    max(0, int(tts_ms)),
                    max(0, int(total_ms)),
                    now,
                ),
            )
        self._emit(
            {
                "kind": "portal.history.saved",
                "devid": devid,
                "turn_id": tid,
                "stt_ms": max(0, int(stt_ms)),
                "llm_ms": max(0, int(llm_ms)),
                "tts_ms": max(0, int(tts_ms)),
                "total_ms": max(0, int(total_ms)),
            }
        )
        return "persisted"

    def _resolve_read_scope(self, *, user_id: str, devid: str) -> tuple[bool, str]:
        """Allow current owner (`created_at >= bound_at`) or read-only prior owner rows; block strangers."""
        dev = self.db.fetchone("SELECT owner_user_id, bound_at FROM devices WHERE devid = ?", (devid,))
        if dev is not None and dev.get("owner_user_id") == user_id:
            return True, str(dev.get("bound_at") or "").strip()
        prior = self.db.fetchone(
            """
            SELECT 1 AS has_prior
            FROM turn_history
            WHERE devid = ? AND COALESCE(NULLIF(owner_user_id, ''), user_id) = ?
            LIMIT 1
            """,
            (devid, user_id),
        )
        if prior is not None:
            return False, ""
        self._emit(
            {
                "kind": "portal.security.idor_blocked",
                "user_id": user_id,
                "target_devid": devid,
                "route": "/api/portal/devices/{devid}/history",
            }
        )
        from baoserver.portal.db import PortalForbiddenError

        raise PortalForbiddenError("PORTAL_TENANT_FORBIDDEN", "tenant does not own device")

    def search(
        self,
        *,
        user_id: str,
        devid: str,
        query: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[TurnHistoryRow], int]:
        """List or keyword-search turns scoped to active or read-only prior owner."""
        is_current_owner, bound_at = self._resolve_read_scope(user_id=user_id, devid=devid)
        eff_limit = max(1, min(100, int(limit)))
        eff_offset = max(0, int(offset))
        clean_q = (query or "").strip()

        owner_expr = "COALESCE(NULLIF(owner_user_id, ''), user_id)"
        clauses = [f"{owner_expr} = ?", "devid = ?"]
        param_list: list[Any] = [user_id, devid]
        if is_current_owner and bound_at:
            clauses.append("created_at >= ?")
            param_list.append(bound_at)
        if clean_q:
            pattern = f"%{_escape_like(clean_q)}%"
            clauses.append("(transcript LIKE ? ESCAPE '\\' OR reply_text LIKE ? ESCAPE '\\')")
            param_list.extend([pattern, pattern])
        where = " AND ".join(clauses)
        params = tuple(param_list)

        total = int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM turn_history WHERE {where}",
                params,
                default=0,
            )
            or 0
        )
        rows = self.db.fetchall(
            f"""
            SELECT turn_id, user_id, owner_user_id, devid, sid, transcript, reply_text,
                   domain, intent, tool_calls_json, stt_ms, llm_ms, tts_ms, total_ms, created_at
            FROM turn_history
            WHERE {where}
            ORDER BY created_at DESC, rowid DESC
            LIMIT ? OFFSET ?
            """,
            (*params, eff_limit, eff_offset),
        )
        return [_row_to_history(r) for r in rows], total

    def delete_turn(self, *, user_id: str, devid: str, turn_id: str) -> bool:
        """Delete one turn record owned by user_id."""
        self._assert_owner(user_id=user_id, devid=devid, route="/api/portal/devices/{devid}/history/{turn_id}")
        clean_tid = (turn_id or "").strip()
        if not clean_tid:
            return False
        with self.db.transaction():
            cnt = self.db.execute(
                "DELETE FROM turn_history WHERE turn_id = ? AND devid = ? AND COALESCE(NULLIF(owner_user_id, ''), user_id) = ?",
                (clean_tid, devid, user_id),
            )
        if cnt > 0:
            self._emit(
                {
                    "kind": "portal.history.deleted",
                    "devid": devid,
                    "turn_id": clean_tid,
                    "count": cnt,
                }
            )
        return cnt > 0

    def clear_device(self, *, user_id: str, devid: str) -> int:
        """Delete all saved history rows for devid belonging to user_id."""
        self._assert_owner(user_id=user_id, devid=devid, route="/api/portal/devices/{devid}/history")
        with self.db.transaction():
            cnt = self.db.execute(
                "DELETE FROM turn_history WHERE devid = ? AND COALESCE(NULLIF(owner_user_id, ''), user_id) = ?",
                (devid, user_id),
            )
        self._emit(
            {
                "kind": "portal.history.deleted",
                "devid": devid,
                "turn_id": "*",
                "count": cnt,
            }
        )
        return cnt
