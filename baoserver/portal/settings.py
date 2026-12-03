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
from baoserver.portal.devices import DEVICE_ID_RX, DeviceRegistry, clean_devid as _clean_devid

VOICE_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MODEL_RX = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_CONTROL_CHARS_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

GEMINI_TTS_VOICES: tuple[tuple[str, str], ...] = (
    ("Kore", "Kore · 預設（沉穩清晰）"),
    ("Zephyr", "Zephyr · 明亮輕快"),
    ("Puck", "Puck · 活潑有朝氣"),
    ("Charon", "Charon · 沉靜知性"),
    ("Fenrir", "Fenrir · 熱情張力"),
    ("Leda", "Leda · 溫柔年輕"),
    ("Orus", "Orus · 堅定果斷"),
    ("Aoede", "Aoede · 輕鬆流暢"),
    ("Callirrhoe", "Callirrhoe · 柔和舒展"),
    ("Autonoe", "Autonoe · 明朗親切"),
    ("Enceladus", "Enceladus · 氣息輕柔"),
    ("Iapetus", "Iapetus · 清亮俐落"),
    ("Umbriel", "Umbriel · 隨和從容"),
    ("Algieba", "Algieba · 圓潤順耳"),
    ("Despina", "Despina · 滑順溫暖"),
    ("Erinome", "Erinome · 清晰明辨"),
    ("Algenib", "Algenib · 低沉磁性"),
    ("Rasalgethi", "Rasalgethi · 條理分明"),
    ("Laomedeia", "Laomedeia · 朝氣爽朗"),
    ("Achernar", "Achernar · 柔和細膩"),
    ("Alnilam", "Alnilam · 穩重可靠"),
    ("Schedar", "Schedar · 平衡自然"),
    ("Gacrux", "Gacrux · 成熟穩健"),
    ("Pulcherrima", "Pulcherrima · 積極有禮"),
    ("Achird", "Achird · 友善親切"),
    ("Zubenelgenubi", "Zubenelgenubi · 隨興自然"),
    ("Vindemiatrix", "Vindemiatrix · 溫和細緻"),
    ("Sadachbia", "Sadachbia · 生動活潑"),
    ("Sadaltager", "Sadaltager · 博學沉穩"),
    ("Sulafat", "Sulafat · 溫暖飽滿"),
)
GEMINI_TTS_VOICE_IDS: frozenset[str] = frozenset(v for v, _ in GEMINI_TTS_VOICES)

ALLOWED_SETTINGS_KEYS: frozenset[str] = frozenset(
    {
        "nickname",
        "tts_provider",
        "tts_voice",
        "tts_speed",
        "llm_provider",
        "llm_model",
        "system_prompt",
        "default_county",
        "save_history",
    }
)
ALLOWED_SETTINGS_PROVIDERS: tuple[str, ...] = (
    "auto",
    "vertex",
    "gemini_ai_studio",
    "openai",
    "openai_compat",
)
ALLOWED_TTS_PROVIDERS: tuple[str, ...] = (
    "auto",
    "vertex_cmsgw",
    "gemini_ai_studio",
)


def normalize_tts_provider(raw: str | None, *, strict: bool = True) -> str:
    clean = str(raw or "").strip().lower()
    if clean in ("", "auto", "vertex_gemini"):
        return "auto"
    if clean in ("vertex_cmsgw", "cmsgw", "cmsgw_relay"):
        return "vertex_cmsgw"
    if clean in ("gemini_ai_studio", "byok_gemini_ai_studio"):
        return "gemini_ai_studio"
    if strict:
        raise PortalValidationError(
            "PORTAL_INVALID_PROVIDER",
            f"unsupported tts_provider {raw!r}; allowed: {ALLOWED_TTS_PROVIDERS}",
        )
    return "auto"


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
    llm_model_explicit: bool = False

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
        registry: DeviceRegistry | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.cfg = cfg
        self.registry = registry or DeviceRegistry(db, cfg, log_fn=log_fn)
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
            tts_provider="auto",
            tts_voice=(self.cfg.tts.voice or "Kore").strip(),
            tts_speed=self.cfg.tts.speed,
            llm_provider=(self.cfg.llm_direct.api or "vertex").strip(),
            llm_model=self._default_llm_model(),
            system_prompt=(self.cfg.llm_direct.system_prompt or "").strip(),
            default_county="臺北市",
            save_history=True,
            updated_at="",
            llm_model_explicit=False,
        )

    def ensure_device(
        self,
        devid: str,
        *,
        owner_user_id: str | None = None,
        legacy_single_device: bool | None = None,
    ) -> dict[str, Any]:
        """Ensure device (+ telemetry row) exists; delegate cleanly to DeviceRegistry."""
        rec = self.registry.register_or_touch(
            devid,
            owner_user_id=owner_user_id,
            legacy_single_device=legacy_single_device,
            touch_turn=False,
        )
        return {
            "devid": rec.devid,
            "owner_user_id": rec.owner_user_id,
            "nickname": rec.nickname,
            "legacy_mode": 1 if rec.legacy_mode else 0,
            "last_seen_at": rec.last_seen_at,
            "last_turn_at": rec.last_turn_at,
            "companion_online": 1 if rec.companion_online else 0,
            "bound_at": rec.bound_at,
        }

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
        raw_prov = str((set_row or {}).get("llm_provider") or "").strip().lower()
        eff_llm_provider = (
            raw_prov
            if raw_prov in ("vertex", "gemini_ai_studio", "openai", "openai_compat")
            else base.llm_provider
        )
        eff_tts_provider = normalize_tts_provider(set_row.get("tts_provider"), strict=False)
        raw_model = str(set_row.get("llm_model") or "").strip()
        model_explicit = bool(raw_model)
        eff_model = raw_model if raw_model else ("" if eff_llm_provider in ("gemini_ai_studio", "openai", "openai_compat") else base.llm_model)
        return EffectiveDevicePolicy(
            devid=clean_devid,
            owner_user_id=base.owner_user_id,
            nickname=base.nickname,
            tts_provider=eff_tts_provider,
            tts_voice=(set_row.get("tts_voice") or base.tts_voice).strip(),
            tts_speed=(float(set_row["tts_speed"]) if set_row.get("tts_speed") is not None else base.tts_speed),
            llm_provider=eff_llm_provider,
            llm_model=eff_model,
            system_prompt=(set_row["system_prompt"] if set_row.get("system_prompt") is not None else base.system_prompt),
            default_county=(
                set_row["default_county"]
                if set_row.get("default_county") is not None
                else base.default_county
            ),
            save_history=bool(int(set_row.get("save_history", 1))),
            updated_at=set_row.get("updated_at") or "",
            llm_model_explicit=model_explicit,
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
            "tts_provider": current.tts_provider,
            "tts_voice": current.tts_voice,
            "tts_speed": current.tts_speed if current.tts_speed is not None else 1.0,
            "llm_provider": current.llm_provider,
            "llm_model": ("" if (not current.llm_model_explicit and current.llm_provider in ("gemini_ai_studio", "openai", "openai_compat")) else current.llm_model),
            "system_prompt": current.system_prompt,
            "default_county": current.default_county,
            "save_history": current.save_history,
        }
        if "tts_provider" in updates:
            out["tts_provider"] = normalize_tts_provider(updates["tts_provider"], strict=True)
        if "llm_provider" in updates:
            raw_lp = str(updates["llm_provider"] or "").strip().lower() or "auto"
            if raw_lp not in ALLOWED_SETTINGS_PROVIDERS:
                raise PortalValidationError(
                    "PORTAL_INVALID_PROVIDER",
                    f"unsupported llm_provider {raw_lp!r}; allowed: {ALLOWED_SETTINGS_PROVIDERS}",
                )
            out["llm_provider"] = self.cfg.llm_direct.api if raw_lp == "auto" else raw_lp
            if "llm_model" not in updates and not current.llm_model_explicit:
                out["llm_model"] = "" if out["llm_provider"] in ("gemini_ai_studio", "openai", "openai_compat") else self._default_llm_model()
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
            is_byok_provider = out["llm_provider"] in ("gemini_ai_studio", "openai", "openai_compat")
            if not raw_m and is_byok_provider:
                out["llm_model"] = ""
            else:
                if not raw_m:
                    raw_m = self._default_llm_model()
                if not MODEL_RX.match(raw_m):
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "llm_model contains invalid characters")
                if out["llm_provider"] == "vertex" and (self.cfg.llm_direct.api or "vertex").lower() == "vertex":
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
                    validated["tts_provider"],
                    validated["tts_voice"],
                    float(validated["tts_speed"]),
                    validated["llm_provider"],
                    validated["llm_model"],
                    validated["system_prompt"],
                    validated["default_county"],
                    1 if validated["save_history"] else 0,
                    now_s,
                ),
            )
        return self.resolve_effective(devid)
