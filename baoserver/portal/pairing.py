"""Zero-ADB 6-digit TTS voice pairing service with anti-hijack locking (A2)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
from typing import Any, Callable
import uuid

from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.db import (
    PortalConflictError,
    PortalDatabase,
    PortalError,
    PortalGoneError,
    PortalRateLimitError,
    PortalValidationError,
    parse_utc_iso,
    utc_now,
    utc_now_iso,
)
from baoserver.portal.devices import DeviceRecord, DeviceRegistry, clean_devid, is_transfer_window_active

PAIRING_TTL_S = 300
PAIRING_MAX_ATTEMPTS = 5
ISSUE_RATE_MAX = 3
TRANSFER_ISSUE_RATE_MAX = 10
ISSUE_RATE_WINDOW_S = 900.0
CLAIM_RATE_MAX = 10
CLAIM_RATE_WINDOW_S = 900.0

_PAIR_TEXT_EDGE_RX = re.compile(r"^[\s,，.。!！?？、~～]+|[\s,，.。!！?？、~～]+$")
_VOICE_PAIR_RX = re.compile(
    r"^(?:請|请|幫我|帮我|麻煩|麻烦|我要){0,2}(?:進行|进行|開始|开始|執行|执行)?(?:裝置|装置|設備|设备|音箱)?(?:配對|配对|綁定|绑定)(?:裝置|装置|設備|设备|音箱|碼|码)?$|"
    r"^(?:請|请|幫我|帮我|麻煩|麻烦|我要){0,2}(?:取得|獲取|获取|查看|說出|说出)(?:裝置|装置|設備|设备|音箱)?(?:配對碼|配对码)$"
)

SPOKEN_ALREADY_OWNED = "此音箱目前已綁定帳號，請先由原擁有者在管理後臺解除綁定後再重新配對。"


def is_pairing_utterance(text: str | None) -> bool:
    """Return True when the recognized voice utterance requests zero-ADB device pairing."""
    if not text:
        return False
    clean = _PAIR_TEXT_EDGE_RX.sub("", str(text).strip())
    if not clean or len(clean) > 24:
        return False
    return bool(_VOICE_PAIR_RX.match(clean))


@dataclass(frozen=True)
class PairingIssueResult:
    ok: bool
    devid: str
    spoken_text: str
    code: str | None = None
    challenge_id: str | None = None
    expires_at: str | None = None
    already_owned: bool = False
    ttl_s: int | None = None


@dataclass(frozen=True)
class PairingClaimResult:
    devid: str
    owner_user_id: str
    bound_at: str
    challenge_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "devid": self.devid,
            "owner_user_id": self.owner_user_id,
            "bound_at": self.bound_at,
            "challenge_id": self.challenge_id,
        }


def _resolve_hmac_key(db: PortalDatabase, explicit_key: bytes | None) -> bytes:
    if explicit_key is not None:
        return hashlib.sha256(b"baoserver-pairing-v1:" + explicit_key).digest()
    with db.transaction():
        existing = db.scalar("SELECT meta_value FROM portal_meta WHERE meta_key = ?", ("pairing_hmac_hex",))
        if existing:
            return bytes.fromhex(str(existing))
        fresh = secrets.token_bytes(32)
        db.execute(
            "INSERT OR IGNORE INTO portal_meta (meta_key, meta_value) VALUES (?, ?)",
            ("pairing_hmac_hex", fresh.hex()),
        )
        stored = db.scalar("SELECT meta_value FROM portal_meta WHERE meta_key = ?", ("pairing_hmac_hex",))
        return bytes.fromhex(str(stored))


class PairingService:
    """Issues 6-digit TTS pairing codes and executes atomic BEGIN IMMEDIATE binds."""

    def __init__(
        self,
        db: PortalDatabase,
        registry: DeviceRegistry,
        *,
        hmac_key: bytes | None = None,
        issue_limiter: SlidingWindowRateLimiter | None = None,
        transfer_issue_limiter: SlidingWindowRateLimiter | None = None,
        claim_limiter: SlidingWindowRateLimiter | None = None,
        now_fn: Callable[[], datetime] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.registry = registry
        self._hmac_key = _resolve_hmac_key(db, hmac_key)
        self.issue_limiter = issue_limiter or SlidingWindowRateLimiter(
            max_attempts=ISSUE_RATE_MAX,
            window_s=ISSUE_RATE_WINDOW_S,
        )
        self.transfer_issue_limiter = transfer_issue_limiter or SlidingWindowRateLimiter(
            max_attempts=TRANSFER_ISSUE_RATE_MAX,
            window_s=ISSUE_RATE_WINDOW_S,
        )
        self.claim_limiter = claim_limiter or SlidingWindowRateLimiter(
            max_attempts=CLAIM_RATE_MAX,
            window_s=CLAIM_RATE_WINDOW_S,
        )
        self._now_fn = now_fn or utc_now
        self._log_fn = log_fn

    def _now(self) -> datetime:
        dt = self._now_fn()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
            except Exception:
                pass

    def _hash_code(self, code: str) -> str:
        return hmac.new(self._hmac_key, code.encode("ascii"), hashlib.sha256).hexdigest()

    @staticmethod
    def _normalize_code(raw_code: str) -> str:
        clean = re.sub(r"[\s-]+", "", str(raw_code or ""))
        if not re.fullmatch(r"\d{6}", clean):
            raise PortalValidationError("PAIR_INVALID_CODE", "pairing code must be 6 digits")
        return clean

    def _insert_pairing_challenge(self, devid: str, *, now_s: str, expires_s: str) -> tuple[str, str]:
        """Invalidate prior unconsumed challenges for devid and insert a fresh 6-digit code."""
        self.db.execute(
            "DELETE FROM pairing_codes WHERE devid = ? AND claimed_at IS NULL",
            (devid,),
        )
        code = f"{secrets.randbelow(1_000_000):06d}"
        challenge_id = str(uuid.uuid4())
        self.db.execute(
            """
            INSERT INTO pairing_codes (
                id, devid, code_hash, expires_at, attempts, max_attempts, claimed_by_user_id, claimed_at, created_at
            )
            VALUES (?, ?, ?, ?, 0, ?, NULL, NULL, ?)
            """,
            (challenge_id, devid, self._hash_code(code), expires_s, PAIRING_MAX_ATTEMPTS, now_s),
        )
        return code, challenge_id

    def issue_transfer_code(
        self,
        devid: str,
        *,
        actor_user_id: str | None = None,
        expires_at: str | None = None,
    ) -> PairingIssueResult:
        """Issue a portal transfer pairing code aligned to an active transfer window."""
        cleaned = clean_devid(devid)
        if not cleaned:
            raise PortalValidationError("PORTAL_INVALID_DEVID", "invalid device id")
        self.transfer_issue_limiter.consume(f"transfer:{cleaned}", error_code="PAIR_RATE_LIMITED")

        now_dt = self._now()
        now_s = utc_now_iso(now_dt)
        with self.db.transaction():
            dev_row = self.db.fetchone(
                """
                SELECT devid, owner_user_id, transfer_allowed_until, transfer_authorized_by
                FROM devices
                WHERE devid = ?
                """,
                (cleaned,),
            )
            if dev_row is None or dev_row.get("owner_user_id") is None or not is_transfer_window_active(dev_row, now_dt):
                raise PortalConflictError(
                    "TRANSFER_WINDOW_INACTIVE",
                    "transfer window is not open for this device",
                )
            if actor_user_id is not None and dev_row.get("owner_user_id") != actor_user_id:
                raise PortalConflictError(
                    "TRANSFER_WINDOW_INACTIVE",
                    "transfer window owner mismatch",
                )
            exp_dt = parse_utc_iso(expires_at or dev_row.get("transfer_allowed_until"))
            if exp_dt is None or exp_dt <= now_dt:
                raise PortalConflictError(
                    "TRANSFER_WINDOW_INACTIVE",
                    "transfer window is not active",
                )
            expires_s = utc_now_iso(exp_dt)
            eff_ttl_s = max(1, int(round((exp_dt - now_dt).total_seconds())))
            code, challenge_id = self._insert_pairing_challenge(cleaned, now_s=now_s, expires_s=expires_s)

        self._emit(
            {
                "kind": "portal.pairing.transfer_code_issued",
                "devid": cleaned,
                "challenge_id": challenge_id,
                "expires_at": expires_s,
                "ttl_s": eff_ttl_s,
            }
        )
        return PairingIssueResult(
            ok=True,
            devid=cleaned,
            spoken_text="",
            code=code,
            challenge_id=challenge_id,
            expires_at=expires_s,
            already_owned=False,
            ttl_s=eff_ttl_s,
        )

    def issue_voice_code(self, devid: str) -> PairingIssueResult:
        """Issue a 6-digit voice pairing code (3/15m per devid; refuses cleanly if already owned)."""
        cleaned = clean_devid(devid)
        if not cleaned:
            raise PortalValidationError("PORTAL_INVALID_DEVID", "invalid device id")
        self.issue_limiter.consume(f"issue:{cleaned}", error_code="PAIR_RATE_LIMITED")

        now_dt = self._now()
        now_s = utc_now_iso(now_dt)
        expires_dt = now_dt + timedelta(seconds=PAIRING_TTL_S)
        is_owned_transfer = False

        with self.db.transaction():
            dev_row = self.db.fetchone(
                """
                SELECT devid, owner_user_id, transfer_allowed_until, transfer_authorized_by
                FROM devices
                WHERE devid = ?
                """,
                (cleaned,),
            )
            if dev_row is not None and dev_row.get("owner_user_id") is not None:
                if not is_transfer_window_active(dev_row, now_dt):
                    self._emit({"kind": "portal.pairing.issue_refused_owned", "devid": cleaned})
                    return PairingIssueResult(
                        ok=False,
                        devid=cleaned,
                        spoken_text=SPOKEN_ALREADY_OWNED,
                        already_owned=True,
                    )
                is_owned_transfer = True
                until_dt = parse_utc_iso(dev_row.get("transfer_allowed_until"))
                assert until_dt is not None
                expires_dt = min(expires_dt, until_dt)

            expires_s = utc_now_iso(expires_dt)

            if dev_row is None:
                self.db.execute(
                    """
                    INSERT INTO devices (devid, owner_user_id, nickname, legacy_mode, last_seen_at)
                    VALUES (?, NULL, '', 0, ?)
                    """,
                    (cleaned, now_s),
                )
            else:
                self.db.execute(
                    "UPDATE devices SET last_seen_at = ? WHERE devid = ?",
                    (now_s, cleaned),
                )
            self.db.execute(
                """
                INSERT OR IGNORE INTO device_telemetry (devid, last_seen_at, total_turns, error_count, latencies_json, updated_at)
                VALUES (?, ?, 0, 0, '[]', ?)
                """,
                (cleaned, now_s, now_s),
            )

            code, challenge_id = self._insert_pairing_challenge(cleaned, now_s=now_s, expires_s=expires_s)

        spoken_digits = "-".join(code)
        if is_owned_transfer:
            spoken_text = f"您的裝置移轉配對碼是 {spoken_digits}，請在移轉有效時間內於新帳號網頁輸入。"
        else:
            spoken_text = f"您的裝置配對碼是 {spoken_digits}，五分鐘內有效，請在網頁輸入。"
        self._emit(
            {
                "kind": "portal.pairing.code_issued",
                "devid": cleaned,
                "challenge_id": challenge_id,
                "expires_at": expires_s,
                "transfer": is_owned_transfer,
            }
        )
        return PairingIssueResult(
            ok=True,
            devid=cleaned,
            spoken_text=spoken_text,
            code=code,
            challenge_id=challenge_id,
            expires_at=expires_s,
            already_owned=False,
        )

    def claim_device_code(
        self,
        *,
        user_id: str,
        code: str,
        client_ip: str = "127.0.0.1",
    ) -> PairingClaimResult:
        """Verify 6-digit code and atomically bind device in BEGIN IMMEDIATE (fail-closed anti-hijack)."""
        clean_ip = (client_ip or "127.0.0.1").strip()
        self.claim_limiter.consume(f"claim_ip:{clean_ip}")
        self.claim_limiter.consume(f"claim_user:{user_id}")

        clean_code = self._normalize_code(code)
        target_hash = self._hash_code(clean_code)
        now_dt = self._now()
        now_s = utc_now_iso(now_dt)

        pending_error: PortalError | None = None
        claim_res: PairingClaimResult | None = None

        with self.db.transaction():
            all_rows = self.db.fetchall(
                """
                SELECT id, devid, code_hash, expires_at, attempts, max_attempts, claimed_by_user_id, claimed_at, created_at
                FROM pairing_codes
                ORDER BY created_at DESC
                LIMIT 128
                """
            )
            matched: dict[str, Any] | None = None
            for row in all_rows:
                if hmac.compare_digest(str(row["code_hash"]), target_hash):
                    matched = row
                    break

            if matched is not None:
                devid = matched["devid"]
                dev_row = self.db.fetchone(
                    """
                    SELECT devid, owner_user_id, transfer_allowed_until, transfer_authorized_by
                    FROM devices
                    WHERE devid = ?
                    """,
                    (devid,),
                )
                prev_owner = dev_row.get("owner_user_id") if dev_row is not None else None
                is_transfer = prev_owner is not None
                if is_transfer and not is_transfer_window_active(dev_row, now_dt):
                    self._emit(
                        {
                            "kind": "portal.pairing.hijack_blocked",
                            "devid": devid,
                            "actor_user_id": user_id,
                        }
                    )
                    raise PortalConflictError(
                        "PAIR_DEVICE_ALREADY_OWNED",
                        "device is already owned by another account",
                    )
                if matched.get("claimed_at") is not None:
                    raise PortalValidationError("PAIR_INVALID_CODE", "pairing code already consumed")
                if int(matched.get("attempts") or 0) >= int(matched.get("max_attempts") or PAIRING_MAX_ATTEMPTS):
                    raise PortalRateLimitError(
                        "PAIR_ATTEMPTS_EXCEEDED",
                        "pairing code locked after too many failed attempts",
                        retry_after=300,
                    )
                exp_dt = parse_utc_iso(matched.get("expires_at"))
                if exp_dt is None or exp_dt <= now_dt:
                    raise PortalGoneError(
                        "PAIR_CODE_EXPIRED",
                        "pairing code expired; ask speaker for a fresh code",
                    )

                if not is_transfer:
                    self.db.execute(
                        """
                        INSERT OR IGNORE INTO devices (devid, owner_user_id, nickname, legacy_mode, last_seen_at)
                        VALUES (?, NULL, '', 0, ?)
                        """,
                        (devid, now_s),
                    )
                    self.db.execute(
                        """
                        INSERT OR IGNORE INTO device_telemetry (devid, last_seen_at, total_turns, error_count, latencies_json, updated_at)
                        VALUES (?, ?, 0, 0, '[]', ?)
                        """,
                        (devid, now_s, now_s),
                    )
                    bound = self.db.execute(
                        """
                        UPDATE devices
                        SET owner_user_id = ?, legacy_mode = 0, bound_at = ?,
                            transfer_allowed_until = NULL, transfer_authorized_by = NULL
                        WHERE devid = ? AND owner_user_id IS NULL
                        """,
                        (user_id, now_s, devid),
                    )
                    if bound != 1:
                        raise PortalConflictError(
                            "PAIR_DEVICE_ALREADY_OWNED",
                            "device is already owned by another account",
                        )
                else:
                    transferred = self.db.execute(
                        """
                        UPDATE devices
                        SET owner_user_id = ?, legacy_mode = 0, bound_at = ?,
                            transfer_allowed_until = NULL, transfer_authorized_by = NULL
                        WHERE devid = ? AND owner_user_id = ?
                        """,
                        (user_id, now_s, devid, prev_owner),
                    )
                    if transferred != 1:
                        raise PortalConflictError(
                            "PAIR_DEVICE_ALREADY_OWNED",
                            "device is already owned by another account",
                        )

                self.db.execute(
                    """
                    UPDATE pairing_codes
                    SET claimed_by_user_id = ?, claimed_at = ?
                    WHERE id = ? AND claimed_at IS NULL
                    """,
                    (user_id, now_s, matched["id"]),
                )
                self.db.execute(
                    """
                    UPDATE pairing_codes
                    SET claimed_at = ?
                    WHERE devid = ? AND claimed_at IS NULL AND id != ?
                    """,
                    (now_s, devid, matched["id"]),
                )
                if is_transfer:
                    self.db.execute(
                        """
                        UPDATE device_settings
                        SET llm_slot_id = NULL, tts_slot_id = NULL, tts_provider = 'sherpa_local', updated_at = ?
                        WHERE devid = ?
                        """,
                        (now_s, devid),
                    )
                    self.db.execute("DELETE FROM agent_voice_leases WHERE devid = ?", (devid,))
                    self.db.execute(
                        """
                        UPDATE agent_credentials SET revoked_at = ?
                        WHERE revoked_at IS NULL AND agent_id IN (SELECT agent_id FROM agent_device_bindings WHERE devid = ?)
                        """,
                        (now_s, devid),
                    )
                    self.db.execute("DELETE FROM agent_device_bindings WHERE devid = ?", (devid,))
                    self._emit(
                        {
                            "kind": "portal.device.transferred",
                            "devid": devid,
                            "from_user_id": prev_owner,
                            "to_user_id": user_id,
                            "challenge_id": matched["id"],
                        }
                    )
                else:
                    self._emit(
                        {
                            "kind": "portal.pairing.claimed",
                            "devid": devid,
                            "user_id": user_id,
                            "challenge_id": matched["id"],
                        }
                    )
                claim_res = PairingClaimResult(
                    devid=devid,
                    owner_user_id=user_id,
                    bound_at=now_s,
                    challenge_id=matched["id"],
                )
            else:
                # Wrong code path: increment attempt counters and commit BEFORE raising.
                active_rows = [
                    r
                    for r in all_rows
                    if r.get("claimed_at") is None
                    and (parse_utc_iso(r.get("expires_at")) or now_dt) > now_dt
                ]
                hit_lockout = False
                for r in active_rows:
                    next_attempts = int(r.get("attempts") or 0) + 1
                    max_att = int(r.get("max_attempts") or PAIRING_MAX_ATTEMPTS)
                    self.db.execute(
                        "UPDATE pairing_codes SET attempts = ? WHERE id = ?",
                        (next_attempts, r["id"]),
                    )
                    if next_attempts >= max_att:
                        hit_lockout = True
                if hit_lockout:
                    pending_error = PortalRateLimitError(
                        "PAIR_ATTEMPTS_EXCEEDED",
                        "pairing code locked after too many failed attempts",
                        retry_after=300,
                    )
                else:
                    pending_error = PortalValidationError("PAIR_INVALID_CODE", "invalid pairing code")

        if pending_error is not None:
            raise pending_error
        assert claim_res is not None
        return claim_res
