"""Multi-tenant MCP External Agent registry, HMAC-SHA256 tokens, step-up reauth & cascade revocation (A1)."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import secrets
from typing import Any, Callable, Iterable, Sequence
import uuid

from baoserver.portal.auth import AuthService
from baoserver.portal.db import (
    PortalConflictError,
    PortalDatabase,
    PortalForbiddenError,
    PortalNotFoundError,
    PortalValidationError,
    utc_now_iso,
)
from baoserver.portal.sessions import SessionContext, SessionStore

ALLOWED_AGENT_SCOPES: tuple[str, ...] = ("read", "control", "media", "alarms", "voice_takeover")
_ALLOWED_SCOPE_SET = frozenset(ALLOWED_AGENT_SCOPES)
_ALLOWED_STATUS_SET = frozenset({"active", "disabled"})
TOKEN_PREFIX_MARK = "bao_"
REAUTH_WINDOW_SECONDS = 300


def _resolve_agent_pepper(db: PortalDatabase, explicit_key: bytes | None) -> bytes:
    if explicit_key is not None:
        return hashlib.sha256(b"baoserver-agent-hmac-v1:" + explicit_key).digest()
    with db.transaction():
        if existing := db.scalar("SELECT meta_value FROM portal_meta WHERE meta_key = ?", ("agent_hmac_pepper_hex",)):
            return bytes.fromhex(str(existing))
        fresh = secrets.token_bytes(32)
        db.execute("INSERT OR IGNORE INTO portal_meta (meta_key, meta_value) VALUES (?, ?)", ("agent_hmac_pepper_hex", fresh.hex()))
        return bytes.fromhex(str(db.scalar("SELECT meta_value FROM portal_meta WHERE meta_key = ?", ("agent_hmac_pepper_hex",))))


def _validate_display_name(raw: Any) -> str:
    if not isinstance(raw, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "display_name must be a string")
    clean = " ".join(raw.strip().split())
    if not clean or len(clean) > 40 or any(ord(ch) < 32 for ch in clean):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "display_name must be 1..40 valid characters")
    return clean


def _normalize_scopes(raw_scopes: Iterable[Any] | None) -> list[str]:
    if raw_scopes is None:
        return list(ALLOWED_AGENT_SCOPES)
    if isinstance(raw_scopes, (str, bytes)):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "scopes must be a list of scope names")
    seen: list[str] = []
    for item in raw_scopes:
        if not (sc := str(item or "").strip()):
            continue
        if sc not in _ALLOWED_SCOPE_SET:
            raise PortalValidationError("PORTAL_INVALID_INPUT", f"unsupported scope: {sc!r}")
        if sc not in seen:
            seen.append(sc)
    if not seen:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "at least one capability scope is required")
    return seen


def _summarize_bindings(bindings: Sequence[dict[str, Any]]) -> tuple[bool, list[str], list[dict[str, Any]]]:
    device_locked, agg_scopes, parsed = True, [], []
    for b in bindings:
        locked = bool(int(b.get("device_locked", 1)))
        if not locked:
            device_locked = False
        sc_list = _parse_scopes_json(b.get("scopes_json"))
        for sc in sc_list:
            if sc not in agg_scopes:
                agg_scopes.append(sc)
        parsed.append({"devid": str(b["devid"]), "nickname": str(b.get("nickname") or ""), "device_locked": locked, "scopes": sc_list})
    return device_locked, (agg_scopes or list(ALLOWED_AGENT_SCOPES)), parsed


def _parse_scopes_json(raw_json: Any) -> list[str]:
    try:
        parsed = json.loads(str(raw_json or "[]"))
        if isinstance(parsed, list):
            return [str(s) for s in parsed if s in _ALLOWED_SCOPE_SET] or list(ALLOWED_AGENT_SCOPES)
    except Exception:
        pass
    return list(ALLOWED_AGENT_SCOPES)


@dataclass(frozen=True)
class AgentAuthContext:
    """Verified bearer credential identity & device-scoped permissions for /portal/mcp."""

    agent_id: str
    user_id: str
    username: str
    role: str
    ytlite_entitled: bool
    display_name: str
    cred_id: str
    token_prefix: str
    device_locked: bool
    allowed_devids: tuple[str, ...]
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class IssuedAgentToken:
    """Single-use response carrier for Step 3 token reveal (never persisted plaintext)."""

    agent: dict[str, Any]
    token: str
    cred_id: str
    token_prefix: str


class AgentStore:
    """Tenant-isolated lifecycle manager for portal_agents, HMAC-SHA256 credentials & bindings."""

    def __init__(
        self,
        db: PortalDatabase,
        auth: AuthService,
        sessions: SessionStore,
        *,
        hmac_key: bytes | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db, self.auth, self.sessions = db, auth, sessions
        self._pepper = _resolve_agent_pepper(db, hmac_key)
        self._log_fn = log_fn

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
            except Exception:
                pass

    def hash_token(self, raw_token: str) -> str:
        """Compute keyed HMAC-SHA256 hex digest without persisting plaintext tokens."""
        return hmac.new(self._pepper, str(raw_token or "").encode("utf-8"), hashlib.sha256).hexdigest()

    @staticmethod
    def _mint_bao_token() -> tuple[str, str]:
        raw = f"{TOKEN_PREFIX_MARK}{secrets.token_urlsafe(32)}"
        return raw, raw[:12]

    def require_reauth(self, ctx: SessionContext, *, password: str | None = None, window_s: int = REAUTH_WINDOW_SECONDS) -> int:
        """Enforce 5-min step-up re-authentication; stamps session on valid password."""
        if password is not None and str(password) != "":
            if not self.auth.verify_user_password(ctx.user_id, str(password)):
                self._emit({"kind": "portal.agents.reauth_failed", "user_id": ctx.user_id, "reason": "bad_password"})
                raise PortalForbiddenError("PORTAL_REAUTH_REQUIRED", "目前密碼驗證失敗，請重新輸入")
            self.sessions.stamp_reauth(ctx.session_id_hash)
            self._emit({"kind": "portal.agents.reauth_ok", "user_id": ctx.user_id})
            return window_s
        if (rem := self.sessions.reauth_remaining_s(ctx, window_s=window_s)) <= 0:
            raise PortalForbiddenError("PORTAL_REAUTH_REQUIRED", "請先驗證目前帳號密碼以繼續操作（5 分鐘內有效）")
        return rem

    def verify_step_up_password(self, ctx: SessionContext, password: str) -> int:
        """Explicitly verify password and stamp session reauth window."""
        if not password:
            raise PortalForbiddenError("PORTAL_REAUTH_REQUIRED", "請輸入目前帳號密碼")
        return self.require_reauth(ctx, password=password)

    def _validate_owned_devices(self, user_id: str, devids: Sequence[Any] | None) -> list[str]:
        if devids is None:
            return []
        if isinstance(devids, (str, bytes)):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "devids must be a list of device IDs")
        cleaned: list[str] = []
        for raw_d in devids:
            if (d := str(raw_d or "").strip()) and d not in cleaned:
                cleaned.append(d)
        for d in cleaned:
            row = self.db.fetchone("SELECT devid, owner_user_id FROM devices WHERE devid = ?", (d,))
            if row is None or str(row.get("owner_user_id") or "") != user_id:
                raise PortalForbiddenError("PORTAL_TENANT_FORBIDDEN", f"裝置 {d} 不屬於目前帳號或尚未綁定")
        return cleaned

    def _load_agent_dict(self, agent_row: dict[str, Any]) -> dict[str, Any]:
        aid = str(agent_row["agent_id"])
        cred = self.db.fetchone(
            "SELECT cred_id, token_prefix, last_used_at, created_at FROM agent_credentials WHERE agent_id = ? AND revoked_at IS NULL ORDER BY created_at DESC LIMIT 1",
            (aid,),
        )
        bindings = self.db.fetchall(
            "SELECT b.devid, b.device_locked, b.scopes_json, COALESCE(d.nickname, '') AS nickname "
            "FROM agent_device_bindings b LEFT JOIN devices d ON d.devid = b.devid WHERE b.agent_id = ? ORDER BY b.created_at ASC",
            (aid,),
        )
        leases = self.db.fetchall(
            "SELECT devid, status, last_heartbeat_at, expires_at FROM agent_voice_leases WHERE agent_id = ? ORDER BY last_heartbeat_at DESC",
            (aid,),
        )
        device_locked, agg_scopes, parsed_bindings = _summarize_bindings(bindings)
        return {
            "agent_id": aid, "display_name": str(agent_row["display_name"]), "status": str(agent_row["status"]),
            "credential": ({"cred_id": str(cred["cred_id"]), "token_prefix": str(cred["token_prefix"]), "last_used_at": cred.get("last_used_at"), "created_at": str(cred["created_at"])} if cred is not None else None),
            "device_locked": device_locked, "scopes": agg_scopes, "bindings": parsed_bindings,
            "voice_leases": [{"devid": str(l["devid"]), "status": str(l["status"]), "last_heartbeat_at": str(l["last_heartbeat_at"]), "expires_at": str(l["expires_at"])} for l in leases],
            "created_at": str(agent_row["created_at"]), "updated_at": str(agent_row["updated_at"]),
        }

    def list_agents(self, user_id: str) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT * FROM portal_agents WHERE user_id = ? ORDER BY created_at DESC, display_name ASC",
            ((user_id or "").strip(),),
        )
        return [self._load_agent_dict(r) for r in rows]

    def get_agent(self, user_id: str, agent_id: str) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT * FROM portal_agents WHERE agent_id = ? AND user_id = ?",
            ((agent_id or "").strip(), (user_id or "").strip()),
        )
        if row is None:
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "agent not found")
        return self._load_agent_dict(row)

    def create_agent(
        self,
        user_id: str,
        *,
        display_name: str,
        devids: Sequence[Any] | None = None,
        device_locked: bool = True,
        scopes: Iterable[Any] | None = None,
    ) -> IssuedAgentToken:
        """Create a tenant-scoped agent, bind devices, and mint a one-time HMAC-stored bao_ token."""
        uid = (user_id or "").strip()
        if not uid:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "user_id required")
        if not isinstance(device_locked, bool):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "device_locked must be a boolean")
        clean_name, norm_scopes = _validate_display_name(display_name), _normalize_scopes(scopes)
        eff_devids = self._validate_owned_devices(uid, devids)
        raw_token, token_prefix = self._mint_bao_token()
        token_hmac = self.hash_token(raw_token)
        agent_id, cred_id, now_s, scopes_json = uuid.uuid4().hex, uuid.uuid4().hex, utc_now_iso(), json.dumps(norm_scopes)

        with self.db.transaction():
            if self.db.fetchone("SELECT agent_id FROM portal_agents WHERE user_id = ? AND display_name = ?", (uid, clean_name)) is not None:
                raise PortalConflictError("PORTAL_CONFLICT", f"代理名稱「{clean_name}」已存在")
            self.db.execute(
                "INSERT INTO portal_agents (agent_id, user_id, display_name, status, created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?)",
                (agent_id, uid, clean_name, now_s, now_s),
            )
            self.db.execute(
                "INSERT INTO agent_credentials (cred_id, agent_id, token_prefix, token_hmac_sha256, last_used_at, revoked_at, created_at) VALUES (?, ?, ?, ?, NULL, NULL, ?)",
                (cred_id, agent_id, token_prefix, token_hmac, now_s),
            )
            for devid in eff_devids:
                self.db.execute(
                    "INSERT INTO agent_device_bindings (binding_id, agent_id, devid, device_locked, scopes_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (uuid.uuid4().hex, agent_id, devid, 1 if device_locked else 0, scopes_json, now_s),
                )
            agent_row = self.db.fetchone("SELECT * FROM portal_agents WHERE agent_id = ?", (agent_id,))
            assert agent_row is not None
            agent_dict = self._load_agent_dict(agent_row)

        self._emit({"kind": "portal.agents.created", "user_id": uid, "agent_id": agent_id, "device_count": len(eff_devids)})
        return IssuedAgentToken(agent=agent_dict, token=raw_token, cred_id=cred_id, token_prefix=token_prefix)

    def update_agent(
        self,
        user_id: str,
        agent_id: str,
        *,
        display_name: str | None = None,
        status: str | None = None,
        devids: Sequence[Any] | None = None,
        device_locked: bool | None = None,
        scopes: Iterable[Any] | None = None,
    ) -> dict[str, Any]:
        """Update agent display name, active/disabled status, or device scope bindings."""
        uid, aid = (user_id or "").strip(), (agent_id or "").strip()
        if status is not None and str(status).strip() not in _ALLOWED_STATUS_SET:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "status must be 'active' or 'disabled'")
        if device_locked is not None and not isinstance(device_locked, bool):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "device_locked must be a boolean")
        clean_name = _validate_display_name(display_name) if display_name is not None else None
        norm_scopes = _normalize_scopes(scopes) if scopes is not None else None
        eff_devids = self._validate_owned_devices(uid, devids) if devids is not None else None
        now_s = utc_now_iso()

        with self.db.transaction():
            cur = self.db.fetchone("SELECT * FROM portal_agents WHERE agent_id = ? AND user_id = ?", (aid, uid))
            if cur is None:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "agent not found")
            if clean_name is not None and clean_name != cur["display_name"]:
                if self.db.fetchone("SELECT agent_id FROM portal_agents WHERE user_id = ? AND display_name = ? AND agent_id != ?", (uid, clean_name, aid)) is not None:
                    raise PortalConflictError("PORTAL_CONFLICT", f"代理名稱「{clean_name}」已存在")

            next_name = clean_name if clean_name is not None else str(cur["display_name"])
            next_status = str(status).strip() if status is not None else str(cur["status"])
            self.db.execute("UPDATE portal_agents SET display_name = ?, status = ?, updated_at = ? WHERE agent_id = ? AND user_id = ?", (next_name, next_status, now_s, aid, uid))
            if next_status == "disabled":
                self.db.execute("DELETE FROM agent_voice_leases WHERE agent_id = ?", (aid,))

            if eff_devids is not None or device_locked is not None or norm_scopes is not None:
                cur_dict = self._load_agent_dict(cur)
                target_devids = eff_devids if eff_devids is not None else [b["devid"] for b in cur_dict["bindings"]]
                target_locked = device_locked if device_locked is not None else cur_dict["device_locked"]
                target_scopes = norm_scopes if norm_scopes is not None else cur_dict["scopes"]
                scopes_json = json.dumps(target_scopes)
                self.db.execute("DELETE FROM agent_device_bindings WHERE agent_id = ?", (aid,))
                for d in target_devids:
                    self.db.execute(
                        "INSERT INTO agent_device_bindings (binding_id, agent_id, devid, device_locked, scopes_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (uuid.uuid4().hex, aid, d, 1 if target_locked else 0, scopes_json, now_s),
                    )
                if target_devids:
                    placeholders = ",".join("?" for _ in target_devids)
                    self.db.execute(f"DELETE FROM agent_voice_leases WHERE agent_id = ? AND devid NOT IN ({placeholders})", (aid, *target_devids))
                else:
                    self.db.execute("DELETE FROM agent_voice_leases WHERE agent_id = ?", (aid,))

            updated = self.db.fetchone("SELECT * FROM portal_agents WHERE agent_id = ?", (aid,))
            assert updated is not None
            out = self._load_agent_dict(updated)

        self._emit({"kind": "portal.agents.updated", "user_id": uid, "agent_id": aid, "status": out["status"]})
        return out

    def rotate_token(self, user_id: str, agent_id: str) -> IssuedAgentToken:
        """Atomically revoke previous credentials and issue a fresh bao_ token."""
        uid, aid = (user_id or "").strip(), (agent_id or "").strip()
        raw_token, token_prefix = self._mint_bao_token()
        token_hmac, cred_id, now_s = self.hash_token(raw_token), uuid.uuid4().hex, utc_now_iso()

        with self.db.transaction():
            row = self.db.fetchone("SELECT * FROM portal_agents WHERE agent_id = ? AND user_id = ?", (aid, uid))
            if row is None:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "agent not found")
            if row["status"] != "active":
                raise PortalConflictError("PORTAL_CONFLICT", "停用中的代理無法輪替金鑰，請先啟用")
            self.db.execute("UPDATE agent_credentials SET revoked_at = ? WHERE agent_id = ? AND revoked_at IS NULL", (now_s, aid))
            self.db.execute(
                "INSERT INTO agent_credentials (cred_id, agent_id, token_prefix, token_hmac_sha256, last_used_at, revoked_at, created_at) VALUES (?, ?, ?, ?, NULL, NULL, ?)",
                (cred_id, aid, token_prefix, token_hmac, now_s),
            )
            self.db.execute("UPDATE portal_agents SET updated_at = ? WHERE agent_id = ?", (now_s, aid))
            updated = self.db.fetchone("SELECT * FROM portal_agents WHERE agent_id = ?", (aid,))
            assert updated is not None
            agent_dict = self._load_agent_dict(updated)

        self._emit({"kind": "portal.agents.token_rotated", "user_id": uid, "agent_id": aid, "cred_id": cred_id})
        return IssuedAgentToken(agent=agent_dict, token=raw_token, cred_id=cred_id, token_prefix=token_prefix)

    def delete_agent(self, user_id: str, agent_id: str) -> bool:
        """Atomically revoke credentials/leases and delete an agent owned by user_id."""
        uid, aid, now_s = (user_id or "").strip(), (agent_id or "").strip(), utc_now_iso()
        with self.db.transaction():
            if self.db.fetchone("SELECT agent_id FROM portal_agents WHERE agent_id = ? AND user_id = ?", (aid, uid)) is None:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "agent not found")
            self.db.execute("UPDATE agent_credentials SET revoked_at = ? WHERE agent_id = ? AND revoked_at IS NULL", (now_s, aid))
            self.db.execute("DELETE FROM agent_voice_leases WHERE agent_id = ?", (aid,))
            self.db.execute("DELETE FROM agent_device_bindings WHERE agent_id = ?", (aid,))
            self.db.execute("DELETE FROM portal_agents WHERE agent_id = ? AND user_id = ?", (aid, uid))
        self._emit({"kind": "portal.agents.deleted", "user_id": uid, "agent_id": aid})
        return True

    def revoke_for_device(self, devid: str) -> int:
        """Cascade-revoke agent credentials, bindings, and voice leases when a device changes owner."""
        if not (clean_dev := (devid or "").strip()):
            return 0
        now_s = utc_now_iso()
        with self.db.transaction():
            self.db.execute("DELETE FROM agent_voice_leases WHERE devid = ?", (clean_dev,))
            rev = self.db.execute(
                "UPDATE agent_credentials SET revoked_at = ? WHERE revoked_at IS NULL AND agent_id IN (SELECT agent_id FROM agent_device_bindings WHERE devid = ?)",
                (now_s, clean_dev),
            )
            self.db.execute("DELETE FROM agent_device_bindings WHERE devid = ?", (clean_dev,))
        return int(rev or 0)

    def revoke_for_user(self, user_id: str) -> int:
        """Cascade-disable agents and revoke credentials/voice leases when a user is disabled/deleted."""
        if not (uid := (user_id or "").strip()):
            return 0
        now_s = utc_now_iso()
        with self.db.transaction():
            self.db.execute("UPDATE portal_agents SET status = 'disabled', updated_at = ? WHERE user_id = ?", (now_s, uid))
            rev = self.db.execute(
                "UPDATE agent_credentials SET revoked_at = ? WHERE revoked_at IS NULL AND agent_id IN (SELECT agent_id FROM portal_agents WHERE user_id = ?)",
                (now_s, uid),
            )
            self.db.execute("DELETE FROM agent_voice_leases WHERE user_id = ?", (uid,))
        return int(rev or 0)

    def verify_token(self, raw_token: str) -> AgentAuthContext | None:
        """Verify Bearer bao_ token via constant-time HMAC-SHA256 comparison & live DB ownership."""
        tok = (raw_token or "").strip()
        if not tok.startswith(TOKEN_PREFIX_MARK) or len(tok) < 24 or len(tok) > 256:
            return None
        prefix, cand_hmac = tok[:12], self.hash_token(tok)
        rows = self.db.fetchall(
            "SELECT c.cred_id, c.token_prefix, c.token_hmac_sha256, a.agent_id, a.user_id, a.display_name, a.status, "
            "u.username, u.role, u.ytlite_entitled, u.disabled_at "
            "FROM agent_credentials c JOIN portal_agents a ON a.agent_id = c.agent_id JOIN users u ON u.user_id = a.user_id "
            "WHERE c.token_prefix = ? AND c.revoked_at IS NULL",
            (prefix,),
        )
        matched = next((r for r in rows if hmac.compare_digest(str(r["token_hmac_sha256"]), cand_hmac)), None)
        if matched is None or matched.get("status") != "active" or matched.get("disabled_at") is not None:
            return None

        self.db.execute("UPDATE agent_credentials SET last_used_at = ? WHERE cred_id = ?", (utc_now_iso(), matched["cred_id"]))
        return self._build_auth_context(matched, str(matched["agent_id"]), str(matched["user_id"]))

    def _build_auth_context(self, row: dict[str, Any], aid: str, uid: str) -> AgentAuthContext:
        bindings = self.db.fetchall(
            "SELECT b.devid, b.device_locked, b.scopes_json FROM agent_device_bindings b JOIN devices d ON d.devid = b.devid "
            "WHERE b.agent_id = ? AND d.owner_user_id = ?",
            (aid, uid),
        )
        device_locked, scopes, parsed = _summarize_bindings(bindings)
        allowed_devids = [b["devid"] for b in parsed]
        if not device_locked:
            for r in self.db.fetchall("SELECT devid FROM devices WHERE owner_user_id = ?", (uid,)):
                if (d := str(r["devid"])) not in allowed_devids:
                    allowed_devids.append(d)
        return AgentAuthContext(
            agent_id=aid, user_id=uid, username=str(row["username"]), role=str(row["role"]),
            ytlite_entitled=bool(int(row.get("ytlite_entitled", 1))), display_name=str(row["display_name"]),
            cred_id=str(row["cred_id"]), token_prefix=str(row["token_prefix"]),
            device_locked=device_locked, allowed_devids=tuple(allowed_devids), scopes=tuple(scopes),
        )

    def reload_auth_context(self, cred_id: str) -> AgentAuthContext | None:
        """Re-validate an active credential by cred_id and return fresh AgentAuthContext or None."""
        if not (cid := (cred_id or "").strip()):
            return None
        row = self.db.fetchone(
            "SELECT c.cred_id, c.token_prefix, a.agent_id, a.user_id, a.display_name, a.status, u.username, u.role, u.ytlite_entitled, u.disabled_at "
            "FROM agent_credentials c JOIN portal_agents a ON a.agent_id = c.agent_id JOIN users u ON u.user_id = a.user_id "
            "WHERE c.cred_id = ? AND c.revoked_at IS NULL",
            (cid,),
        )
        if row is None or row.get("status") != "active" or row.get("disabled_at") is not None:
            return None
        return self._build_auth_context(row, str(row["agent_id"]), str(row["user_id"]))


__all__ = ["ALLOWED_AGENT_SCOPES", "AgentAuthContext", "AgentStore", "IssuedAgentToken", "REAUTH_WINDOW_SECONDS", "TOKEN_PREFIX_MARK"]
