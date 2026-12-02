"""Live per-device settings resolution, validation, and hardware deviceid extraction (A2/A3)."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.agent.llm_direct import (
    ALLOWED_VERTEX_LLM_MODELS,
    FORBIDDEN_VERTEX_LLM_MODELS,
)
from baoserver.agent.tools.weather import CANONICAL_LOCATIONS, normalize_taiwan_location
from baoserver.core.config import BaoConfig
from baoserver.portal.db import (
    PortalDatabase,
    PortalError,
    PortalValidationError,
    utc_now_iso,
)

DEVICE_ID_RX = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
VOICE_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MODEL_RX = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_CONTROL_CHARS_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

ALLOWED_SETTINGS_KEYS: frozenset[str] = frozenset(
    {
        "nickname",
        "tts_voice",
        "tts_speed",
        "llm_model",
        "system_prompt",
        "default_county",
        "save_history",
    }
)


def _clean_devid(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or not DEVICE_ID_RX.match(s):
        return None
    return s


def _extract_devid_from_semantics(raw: Any) -> str | None:
    if isinstance(raw, dict):
        return _clean_devid(raw.get("deviceid") or raw.get("devid"))
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    # Real Baobao traffic appends a trailing "&<signature>" query parameter after the JSON object.
    candidates = [text]
    if "%" in text:
        candidates.append(urllib.parse.unquote_plus(text))
    for cand in candidates:
        brace = cand.find("{")
        if brace != -1:
            try:
                obj, _ = json.JSONDecoder().raw_decode(cand[brace:])
                if isinstance(obj, dict):
                    did = _clean_devid(obj.get("deviceid") or obj.get("devid"))
                    if did:
                        return did
            except Exception:
                pass
        try:
            qs = urllib.parse.parse_qs(cand, keep_blank_values=False)
            for key in ("deviceid", "devid"):
                vals = qs.get(key)
                if vals:
                    did = _clean_devid(vals[0])
                    if did:
                        return did
        except Exception:
            pass
    return None


def extract_device_id(
    hdr: Mapping[str, Any] | None = None,
    form: Mapping[str, Any] | None = None,
    *,
    default_id: str = "bao-01",
) -> str:
    """Extract hardware deviceid from h2asr packet headers or HTTP form, else return default_id."""
    if hdr:
        did = _extract_devid_from_semantics(hdr.get("user_semantics"))
        if did:
            return did
        for key in ("deviceid", "devid"):
            did = _clean_devid(hdr.get(key))
            if did:
                return did
    if form:
        for key in ("user_semantics", "params"):
            did = _extract_devid_from_semantics(form.get(key))
            if did:
                return did
        for key in ("deviceid", "devid"):
            did = _clean_devid(form.get(key))
            if did:
                return did
    return _clean_devid(default_id) or "bao-01"


@dataclass(frozen=True)
class EffectiveDevicePolicy:
    devid: str
    owner_user_id: str | None
    nickname: str
    tts_provider: str
    tts_voice: str
    tts_speed: float | None
    llm_provider: str
    llm_model: str
    system_prompt: str
    default_county: str
    save_history: bool
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "devid": self.devid,
            "owner_user_id": self.owner_user_id,
            "nickname": self.nickname,
            "tts_provider": self.tts_provider,
            "tts_voice": self.tts_voice,
            "tts_speed": self.tts_speed,
            "llm_provider": self.llm_provider,
            "llm_model": self.llm_model,
            "system_prompt": self.system_prompt,
            "default_county": self.default_county,
            "save_history": self.save_history,
            "updated_at": self.updated_at,
        }


class SettingsStore:
    """Manages live per-device configuration without restarting voice listeners."""

    def __init__(
        self,
        db: PortalDatabase,
        cfg: BaoConfig,
        *,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.cfg = cfg
        self._log_fn = log_fn

    def _emit_idor(self, user_id: str, devid: str, route: str) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(
                    {
                        "kind": "portal.security.idor_blocked",
                        "user_id": user_id,
                        "target_devid": devid,
                        "route": route,
                    }
                )
            except Exception:
                pass

    def _default_llm_model(self) -> str:
        if (self.cfg.llm_direct.api or "vertex").lower() == "openai":
            return (self.cfg.llm_direct.openai_model or self.cfg.llm_direct.model or "gemini-3-flash-preview").strip()
        return (self.cfg.llm_direct.model or "gemini-3-flash-preview").strip()

    def _default_policy(self, devid: str, *, owner_user_id: str | None = None, nickname: str = "") -> EffectiveDevicePolicy:
        return EffectiveDevicePolicy(
            devid=devid,
            owner_user_id=owner_user_id,
            nickname=nickname,
            tts_provider=(self.cfg.tts.provider or "sherpa_vits").strip(),
            tts_voice=(self.cfg.tts.voice or "Kore").strip(),
            tts_speed=self.cfg.tts.speed,
            llm_provider=(self.cfg.llm_direct.api or "vertex").strip(),
            llm_model=self._default_llm_model(),
            system_prompt=(self.cfg.llm_direct.system_prompt or "").strip(),
            default_county="臺北市",
            save_history=True,
            updated_at="",
        )

    def _find_legacy_owner_id(self) -> str | None:
        row = self.db.fetchone(
            """
            SELECT user_id
            FROM users
            WHERE disabled_at IS NULL AND role = 'owner'
            ORDER BY created_at ASC
            LIMIT 1
            """
        )
        return row["user_id"] if row else None

    def ensure_device(
        self,
        devid: str,
        *,
        owner_user_id: str | None = None,
        legacy_single_device: bool | None = None,
    ) -> dict[str, Any]:
        """Ensure device (+ telemetry row) exists; in Phase 1 legacy mode bind unclaimed LAN speaker to owner."""
        clean_devid = _clean_devid(devid)
        if not clean_devid:
            raise PortalValidationError("PORTAL_INVALID_DEVID", "invalid device id")
        legacy_mode = (
            self.cfg.portal.legacy_single_device
            if legacy_single_device is None
            else bool(legacy_single_device)
        )
        now_s = utc_now_iso()
        with self.db.transaction():
            row = self.db.fetchone(
                """
                SELECT devid, owner_user_id, nickname, legacy_mode, last_seen_at, last_turn_at, companion_online, bound_at
                FROM devices
                WHERE devid = ?
                """,
                (clean_devid,),
            )
            eff_owner = owner_user_id
            if eff_owner is None and legacy_mode:
                eff_owner = self._find_legacy_owner_id()

            if row is None:
                self.db.execute(
                    """
                    INSERT INTO devices (
                        devid, owner_user_id, nickname, legacy_mode, last_seen_at, bound_at
                    )
                    VALUES (?, ?, '', ?, ?, ?)
                    """,
                    (
                        clean_devid,
                        eff_owner,
                        1 if (legacy_mode and eff_owner is not None) else 0,
                        now_s,
                        now_s if eff_owner is not None else None,
                    ),
                )
                row = self.db.fetchone("SELECT * FROM devices WHERE devid = ?", (clean_devid,))
            elif row.get("owner_user_id") is None and eff_owner is not None and legacy_mode:
                self.db.execute(
                    """
                    UPDATE devices
                    SET owner_user_id = ?, legacy_mode = 1, bound_at = COALESCE(bound_at, ?), last_seen_at = ?
                    WHERE devid = ? AND owner_user_id IS NULL
                    """,
                    (eff_owner, now_s, now_s, clean_devid),
                )
                row = self.db.fetchone("SELECT * FROM devices WHERE devid = ?", (clean_devid,))

            self.db.execute(
                """
                INSERT OR IGNORE INTO device_telemetry (devid, last_seen_at, total_turns, error_count, latencies_json, updated_at)
                VALUES (?, ?, 0, 0, '[]', ?)
                """,
                (clean_devid, now_s, now_s),
            )
        assert row is not None
        return row

    def resolve_effective(
        self,
        devid: str,
        *,
        ensure_device_row: bool = False,
    ) -> EffectiveDevicePolicy:
        """Resolve live per-device effective policy merged over static BaoConfig defaults."""
        clean_devid = _clean_devid(devid) or self.cfg.device.default_id
        if ensure_device_row:
            self.ensure_device(clean_devid)

        dev_row = self.db.fetchone(
            "SELECT devid, owner_user_id, nickname FROM devices WHERE devid = ?",
            (clean_devid,),
        )
        set_row = self.db.fetchone(
            """
            SELECT devid, tts_provider, tts_voice, tts_speed, llm_provider,
                   llm_model, system_prompt, default_county, save_history, updated_at
            FROM device_settings
            WHERE devid = ?
            """,
            (clean_devid,),
        )
        base = self._default_policy(
            clean_devid,
            owner_user_id=(dev_row or {}).get("owner_user_id"),
            nickname=(dev_row or {}).get("nickname") or "",
        )
        if set_row is None:
            return base
        return EffectiveDevicePolicy(
            devid=clean_devid,
            owner_user_id=base.owner_user_id,
            nickname=base.nickname,
            tts_provider=base.tts_provider,
            tts_voice=(set_row.get("tts_voice") or base.tts_voice).strip(),
            tts_speed=(float(set_row["tts_speed"]) if set_row.get("tts_speed") is not None else base.tts_speed),
            llm_provider=base.llm_provider,
            llm_model=(set_row.get("llm_model") or base.llm_model).strip(),
            system_prompt=(set_row["system_prompt"] if set_row.get("system_prompt") is not None else base.system_prompt),
            default_county=(
                set_row["default_county"]
                if set_row.get("default_county") is not None
                else base.default_county
            ),
            save_history=bool(int(set_row.get("save_history", 1))),
            updated_at=set_row.get("updated_at") or "",
        )

    def get_settings_for_user(self, *, user_id: str, devid: str) -> EffectiveDevicePolicy:
        try:
            self.db.assert_device_owner(devid, user_id)
        except PortalError as exc:
            if exc.code == "PORTAL_TENANT_FORBIDDEN":
                self._emit_idor(user_id, devid, "/api/portal/devices/{devid}/settings")
            raise
        return self.resolve_effective(devid)

    def _validate_updates(self, updates: Mapping[str, Any], current: EffectiveDevicePolicy) -> dict[str, Any]:
        if not isinstance(updates, Mapping):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "settings payload must be a JSON object")
        unknown = set(updates.keys()) - ALLOWED_SETTINGS_KEYS
        if unknown:
            raise PortalValidationError(
                "PORTAL_INVALID_INPUT",
                f"unsupported settings fields: {sorted(unknown)}",
            )
        out: dict[str, Any] = {
            "nickname": current.nickname,
            "tts_voice": current.tts_voice,
            "tts_speed": current.tts_speed if current.tts_speed is not None else 1.0,
            "llm_model": current.llm_model,
            "system_prompt": current.system_prompt,
            "default_county": current.default_county,
            "save_history": current.save_history,
        }
        if "nickname" in updates:
            val = _CONTROL_CHARS_RX.sub("", str(updates["nickname"] or "")).strip()
            if len(val) > 64:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "nickname must be <= 64 characters")
            out["nickname"] = val

        if "tts_voice" in updates:
            raw_v = str(updates["tts_voice"] or "").strip()
            if not raw_v:
                raw_v = (self.cfg.tts.voice or "Kore").strip()
            if not VOICE_RX.match(raw_v):
                raise PortalValidationError(
                    "PORTAL_INVALID_INPUT",
                    "tts_voice must match [A-Za-z0-9_-]{1,64}",
                )
            out["tts_voice"] = raw_v

        if "tts_speed" in updates:
            raw_s = updates["tts_speed"]
            if raw_s is None or raw_s == "":
                out["tts_speed"] = float(self.cfg.tts.speed) if self.cfg.tts.speed is not None else 1.0
            else:
                if isinstance(raw_s, bool):
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "tts_speed must be a number")
                try:
                    spd = float(raw_s)
                except (TypeError, ValueError) as exc:
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "tts_speed must be a number") from exc
                if not (0.5 <= spd <= 2.0):
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "tts_speed must be within 0.5..2.0")
                out["tts_speed"] = round(spd, 2)

        if "llm_model" in updates:
            raw_m = str(updates["llm_model"] or "").strip()
            if not raw_m:
                raw_m = self._default_llm_model()
            if not MODEL_RX.match(raw_m):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "llm_model contains invalid characters")
            if (self.cfg.llm_direct.api or "vertex").lower() == "vertex":
                if raw_m in FORBIDDEN_VERTEX_LLM_MODELS or raw_m not in ALLOWED_VERTEX_LLM_MODELS:
                    raise PortalValidationError(
                        "PORTAL_INVALID_MODEL",
                        f"unsupported vertex llm_model {raw_m!r}; allowed: {ALLOWED_VERTEX_LLM_MODELS}",
                    )
            out["llm_model"] = raw_m

        if "system_prompt" in updates:
            raw_p = updates["system_prompt"]
            if raw_p is None:
                raw_p = ""
            if not isinstance(raw_p, str):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "system_prompt must be a string")
            cleaned_p = _CONTROL_CHARS_RX.sub("", raw_p).strip()
            if len(cleaned_p) > 4000:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "system_prompt must be <= 4000 characters")
            out["system_prompt"] = cleaned_p

        if "default_county" in updates:
            raw_c = str(updates["default_county"] or "").strip()
            if not raw_c:
                out["default_county"] = "臺北市"
            else:
                norm_c = normalize_taiwan_location(raw_c)
                if norm_c not in CANONICAL_LOCATIONS:
                    raise PortalValidationError(
                        "PORTAL_INVALID_COUNTY",
                        f"unsupported Taiwan county {raw_c!r}",
                    )
                out["default_county"] = norm_c

        if "save_history" in updates:
            raw_h = updates["save_history"]
            if isinstance(raw_h, bool):
                out["save_history"] = raw_h
            elif isinstance(raw_h, int) and raw_h in (0, 1):
                out["save_history"] = bool(raw_h)
            else:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "save_history must be a boolean")

        return out

    def update_settings(
        self,
        *,
        user_id: str,
        devid: str,
        updates: Mapping[str, Any],
    ) -> EffectiveDevicePolicy:
        """Validate and persist live per-device overrides strictly scoped to device owner."""
        try:
            self.db.assert_device_owner(devid, user_id)
        except PortalError as exc:
            if exc.code == "PORTAL_TENANT_FORBIDDEN":
                self._emit_idor(user_id, devid, "/api/portal/devices/{devid}/settings")
            raise
        current = self.resolve_effective(devid)
        validated = self._validate_updates(updates, current)
        now_s = utc_now_iso()
        with self.db.transaction():
            self.db.execute(
                "UPDATE devices SET nickname = ? WHERE devid = ? AND owner_user_id = ?",
                (validated["nickname"], devid, user_id),
            )
            self.db.execute(
                """
                INSERT INTO device_settings (
                    devid, tts_provider, tts_voice, tts_speed, llm_provider,
                    llm_model, system_prompt, default_county, save_history, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(devid) DO UPDATE SET
                    tts_provider = excluded.tts_provider,
                    tts_voice = excluded.tts_voice,
                    tts_speed = excluded.tts_speed,
                    llm_provider = excluded.llm_provider,
                    llm_model = excluded.llm_model,
                    system_prompt = excluded.system_prompt,
                    default_county = excluded.default_county,
                    save_history = excluded.save_history,
                    updated_at = excluded.updated_at
                """,
                (
                    devid,
                    current.tts_provider,
                    validated["tts_voice"],
                    float(validated["tts_speed"]),
                    current.llm_provider,
                    validated["llm_model"],
                    validated["system_prompt"],
                    validated["default_county"],
                    1 if validated["save_history"] else 0,
                    now_s,
                ),
            )
        return self.resolve_effective(devid)
