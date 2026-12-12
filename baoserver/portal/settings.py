"""Live per-device settings resolution, validation, and hardware deviceid extraction (A2/A3)."""
from __future__ import annotations

from dataclasses import dataclass, field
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
    PortalForbiddenError,
    PortalValidationError,
    utc_now_iso,
)
from baoserver.portal.devices import DEVICE_ID_RX, DeviceRegistry, clean_devid as _clean_devid

VOICE_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MODEL_RX = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_HHMM_RX = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_CONTROL_CHARS_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

ZERO_AI_CONTROL_KEYS: tuple[str, ...] = (
    "volume",
    "clock",
    "bluetooth",
    "playback",
    "sleep_timer",
    "alarms_timers",
)
DEFAULT_ZERO_AI_CONTROLS: dict[str, bool] = {k: True for k in ZERO_AI_CONTROL_KEYS}
DEFAULT_DND_CONFIG: dict[str, Any] = {"enabled": False, "start_hhmm": "23:00", "end_hhmm": "07:00"}
ALLOWED_LOCALES: tuple[str, ...] = ("zh-TW", "zh-CN", "en-US")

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
        "llm_slot_id",
        "tts_slot_id",
        "max_history_turns",
        "locale",
        "clock_24h",
        "zero_ai_controls",
        "dnd_config",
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
    "sherpa_local",
    "slot",
    "auto",
    "vertex_cmsgw",
    "gemini_ai_studio",
)
_TTS_SLOT_KINDS: frozenset[str] = frozenset({"cmsgw_relay", "gcp_vertex", "gemini_ai_studio", "vertex_oauth"})


def normalize_tts_provider(raw: str | None, *, strict: bool = True) -> str:
    clean = str(raw or "").strip().lower()
    if clean in ("", "sherpa_local", "sherpa_vits", "auto", "vertex_gemini"):
        return "sherpa_local"
    if clean in ("slot", "byok_slot"):
        return "slot"
    if clean in ("vertex_cmsgw", "cmsgw", "cmsgw_relay"):
        return "vertex_cmsgw"
    if clean in ("gemini_ai_studio", "byok_gemini_ai_studio"):
        return "gemini_ai_studio"
    if strict:
        raise PortalValidationError(
            "PORTAL_INVALID_PROVIDER",
            f"unsupported tts_provider {raw!r}; allowed: {ALLOWED_TTS_PROVIDERS}",
        )
    return "sherpa_local"


def _parse_zero_ai_controls(raw: Any) -> dict[str, bool]:
    base = dict(DEFAULT_ZERO_AI_CONTROLS)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return base
    if not isinstance(raw, Mapping):
        return base
    for key in ZERO_AI_CONTROL_KEYS:
        if key in raw and isinstance(raw[key], (bool, int)):
            base[key] = bool(raw[key])
    return base


def _parse_dnd_config(raw: Any) -> dict[str, Any]:
    base = dict(DEFAULT_DND_CONFIG)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return base
    if not isinstance(raw, Mapping):
        return base
    if "enabled" in raw and isinstance(raw["enabled"], (bool, int)):
        base["enabled"] = bool(raw["enabled"])
    for key in ("start_hhmm", "end_hhmm"):
        val = str(raw.get(key) or "").strip()
        if _HHMM_RX.match(val):
            base[key] = val
    return base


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
    llm_slot_id: str = "none"
    tts_slot_id: str = "none"
    max_history_turns: int = 10
    locale: str = "zh-TW"
    clock_24h: bool = True
    zero_ai_controls: dict[str, bool] = field(default_factory=lambda: dict(DEFAULT_ZERO_AI_CONTROLS))
    dnd_config: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_DND_CONFIG))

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
            "llm_slot_id": self.llm_slot_id,
            "tts_slot_id": self.tts_slot_id,
            "max_history_turns": self.max_history_turns,
            "locale": self.locale,
            "clock_24h": self.clock_24h,
            "zero_ai_controls": dict(self.zero_ai_controls),
            "dnd_config": dict(self.dnd_config),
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
            tts_provider="sherpa_local",
            tts_voice=(self.cfg.tts.voice or "Kore").strip(),
            tts_speed=self.cfg.tts.speed,
            llm_provider=(self.cfg.llm_direct.api or "vertex").strip(),
            llm_model=self._default_llm_model(),
            system_prompt=(self.cfg.llm_direct.system_prompt or "").strip(),
            default_county="臺北市",
            save_history=True,
            updated_at="",
            llm_model_explicit=False,
            llm_slot_id="none",
            tts_slot_id="none",
            max_history_turns=10,
            locale=(str(getattr(self.cfg.device, "locale", "zh-TW") or "zh-TW").strip() or "zh-TW"),
            clock_24h=True,
            zero_ai_controls=dict(DEFAULT_ZERO_AI_CONTROLS),
            dnd_config=dict(DEFAULT_DND_CONFIG),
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
                   llm_model, system_prompt, default_county, save_history,
                   llm_slot_id, tts_slot_id, max_history_turns, locale,
                   clock_24h, zero_ai_controls_json, dnd_config_json, updated_at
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
        raw_llm_slot = str(set_row.get("llm_slot_id") or "").strip() or "none"
        raw_tts_slot = str(set_row.get("tts_slot_id") or "").strip() or "none"
        max_hist = set_row.get("max_history_turns")
        eff_hist = base.max_history_turns if max_hist is None else max(0, min(20, int(max_hist)))
        eff_loc = str(set_row.get("locale") or "").strip() or base.locale
        if eff_loc not in ALLOWED_LOCALES:
            eff_loc = base.locale
        eff_clock24 = bool(int(set_row.get("clock_24h", 1)))
        eff_zctl = _parse_zero_ai_controls(set_row.get("zero_ai_controls_json"))
        eff_dnd = _parse_dnd_config(set_row.get("dnd_config_json"))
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
            llm_slot_id=raw_llm_slot,
            tts_slot_id=raw_tts_slot,
            max_history_turns=eff_hist,
            locale=eff_loc,
            clock_24h=eff_clock24,
            zero_ai_controls=eff_zctl,
            dnd_config=eff_dnd,
        )

    def get_settings_for_user(self, *, user_id: str, devid: str) -> EffectiveDevicePolicy:
        try:
            self.db.assert_device_owner(devid, user_id)
        except PortalError as exc:
            if exc.code == "PORTAL_TENANT_FORBIDDEN":
                self._emit_idor(user_id, devid, "/api/portal/devices/{devid}/settings")
            raise
        return self.resolve_effective(devid)

    def _assert_owned_slot(self, *, user_id: str, slot_id: str, field_name: str, require_tts_capable: bool = False) -> str:
        clean_sid = str(slot_id or "").strip()
        if not clean_sid or clean_sid.lower() == "none":
            return "none"
        row = self.db.fetchone(
            "SELECT slot_id, user_id, provider_kind FROM user_credentials WHERE slot_id = ?",
            (clean_sid,),
        )
        if row is None:
            raise PortalValidationError("PORTAL_INVALID_INPUT", f"unknown {field_name}: {clean_sid!r}")
        if row["user_id"] != user_id:
            raise PortalForbiddenError(
                "PORTAL_TENANT_FORBIDDEN",
                f"PORTAL_SLOT_OWNERSHIP_MISMATCH: {field_name} does not belong to current user",
            )
        if require_tts_capable and str(row["provider_kind"]) not in _TTS_SLOT_KINDS:
            raise PortalValidationError(
                "PORTAL_INVALID_PROVIDER",
                f"{field_name} provider_kind {row['provider_kind']!r} does not support TTS synthesis",
            )
        return clean_sid

    def _validate_updates(self, updates: Mapping[str, Any], current: EffectiveDevicePolicy, *, user_id: str) -> dict[str, Any]:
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
            "llm_slot_id": current.llm_slot_id,
            "tts_slot_id": current.tts_slot_id,
            "max_history_turns": current.max_history_turns,
            "locale": current.locale,
            "clock_24h": current.clock_24h,
            "zero_ai_controls": dict(current.zero_ai_controls),
            "dnd_config": dict(current.dnd_config),
        }
        if "llm_slot_id" in updates:
            raw_lsid = updates["llm_slot_id"]
            out["llm_slot_id"] = self._assert_owned_slot(
                user_id=user_id,
                slot_id="" if raw_lsid is None else str(raw_lsid),
                field_name="llm_slot_id",
            )
        if "tts_slot_id" in updates:
            raw_tsid = updates["tts_slot_id"]
            out["tts_slot_id"] = self._assert_owned_slot(
                user_id=user_id,
                slot_id="" if raw_tsid is None else str(raw_tsid),
                field_name="tts_slot_id",
                require_tts_capable=True,
            )
        if "tts_provider" in updates:
            out["tts_provider"] = normalize_tts_provider(updates["tts_provider"], strict=True)
        if out["tts_provider"] == "slot" and out["tts_slot_id"] == "none":
            raise PortalValidationError("PORTAL_INVALID_INPUT", "tts_slot_id is required when tts_provider='slot'")
        if out["tts_provider"] == "sherpa_local" and "tts_slot_id" not in updates:
            out["tts_slot_id"] = out["tts_slot_id"]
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

        if "max_history_turns" in updates:
            raw_mt = updates["max_history_turns"]
            if isinstance(raw_mt, bool):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "max_history_turns must be an integer")
            try:
                mt = int(raw_mt)
            except (TypeError, ValueError) as exc:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "max_history_turns must be an integer") from exc
            if mt < 0 or mt > 20:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "max_history_turns must be within 0..20")
            out["max_history_turns"] = mt

        if "locale" in updates:
            raw_loc = str(updates["locale"] or "").strip()
            if raw_loc not in ALLOWED_LOCALES:
                raise PortalValidationError("PORTAL_INVALID_INPUT", f"locale must be one of {ALLOWED_LOCALES}")
            out["locale"] = raw_loc

        if "clock_24h" in updates:
            raw_c24 = updates["clock_24h"]
            if isinstance(raw_c24, bool):
                out["clock_24h"] = raw_c24
            elif isinstance(raw_c24, int) and raw_c24 in (0, 1):
                out["clock_24h"] = bool(raw_c24)
            else:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "clock_24h must be a boolean")

        if "zero_ai_controls" in updates:
            raw_zc = updates["zero_ai_controls"]
            if not isinstance(raw_zc, Mapping):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "zero_ai_controls must be a JSON object")
            bad_zk = set(raw_zc.keys()) - set(ZERO_AI_CONTROL_KEYS)
            if bad_zk:
                raise PortalValidationError("PORTAL_INVALID_INPUT", f"unsupported zero_ai_controls keys: {sorted(bad_zk)}")
            merged_zc = dict(out["zero_ai_controls"])
            for zk, zv in raw_zc.items():
                if not isinstance(zv, bool):
                    raise PortalValidationError("PORTAL_INVALID_INPUT", f"zero_ai_controls.{zk} must be a boolean")
                merged_zc[zk] = zv
            out["zero_ai_controls"] = merged_zc

        if "dnd_config" in updates:
            raw_dnd = updates["dnd_config"]
            if not isinstance(raw_dnd, Mapping):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "dnd_config must be a JSON object")
            merged_dnd = dict(out["dnd_config"])
            if "enabled" in raw_dnd:
                if not isinstance(raw_dnd["enabled"], bool):
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "dnd_config.enabled must be a boolean")
                merged_dnd["enabled"] = raw_dnd["enabled"]
            for dk in ("start_hhmm", "end_hhmm"):
                if dk in raw_dnd:
                    dv = str(raw_dnd[dk] or "").strip()
                    if not _HHMM_RX.match(dv):
                        raise PortalValidationError("PORTAL_INVALID_INPUT", f"dnd_config.{dk} must be HH:MM (00:00..23:59)")
                    merged_dnd[dk] = dv
            out["dnd_config"] = merged_dnd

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
        validated = self._validate_updates(updates, current, user_id=user_id)
        now_s = utc_now_iso()
        db_llm_slot = None if validated["llm_slot_id"] == "none" else validated["llm_slot_id"]
        db_tts_slot = None if validated["tts_slot_id"] == "none" else validated["tts_slot_id"]
        with self.db.transaction():
            self.db.execute(
                "UPDATE devices SET nickname = ? WHERE devid = ? AND owner_user_id = ?",
                (validated["nickname"], devid, user_id),
            )
            self.db.execute(
                """
                INSERT INTO device_settings (
                    devid, tts_provider, tts_voice, tts_speed, llm_provider,
                    llm_model, system_prompt, default_county, save_history,
                    llm_slot_id, tts_slot_id, max_history_turns, locale,
                    clock_24h, zero_ai_controls_json, dnd_config_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(devid) DO UPDATE SET
                    tts_provider = excluded.tts_provider,
                    tts_voice = excluded.tts_voice,
                    tts_speed = excluded.tts_speed,
                    llm_provider = excluded.llm_provider,
                    llm_model = excluded.llm_model,
                    system_prompt = excluded.system_prompt,
                    default_county = excluded.default_county,
                    save_history = excluded.save_history,
                    llm_slot_id = excluded.llm_slot_id,
                    tts_slot_id = excluded.tts_slot_id,
                    max_history_turns = excluded.max_history_turns,
                    locale = excluded.locale,
                    clock_24h = excluded.clock_24h,
                    zero_ai_controls_json = excluded.zero_ai_controls_json,
                    dnd_config_json = excluded.dnd_config_json,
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
                    db_llm_slot,
                    db_tts_slot,
                    int(validated["max_history_turns"]),
                    validated["locale"],
                    1 if validated["clock_24h"] else 0,
                    json.dumps(validated["zero_ai_controls"], separators=(",", ":")),
                    json.dumps(validated["dnd_config"], separators=(",", ":")),
                    now_s,
                ),
            )
        return self.resolve_effective(devid)
